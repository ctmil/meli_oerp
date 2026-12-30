# -*- coding: utf-8 -*-
##############################################################################
#
#    OpenERP, Open Source Management Solution
#    Copyright (C) 2004-2009 Tiny SPRL (<http://tiny.be>).
#
#    This program is free software: you can redistribute it and/or modify
#    it under the terms of the GNU Affero General Public License as
#    published by the Free Software Foundation, either version 3 of the
#    License, or (at your option) any later version.
#
#    This program is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU Affero General Public License for more details.
#
#    You should have received a copy of the GNU Affero General Public License
#    along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
##############################################################################

from odoo import fields, models, api
import logging
from .meli_oerp_config import *
from .import_lock import meli_import_guard as _meli_import_guard


import json
import hashlib

import logging
_logger = logging.getLogger(__name__)

# 26.661: envios cuyo GET /shipments/<id>/sla dio 403 -> monotonic del 403 (por proceso, TTL 24 h).
from time import monotonic as _sla_mono
_MELI_SLA_403 = {}
_MELI_SLA_403_TTL = 24 * 3600

from urllib.request import urlopen
import requests
import base64
import io
import zipfile
try:
    base64encode = base64.encodestring
except:
    base64encode = base64.encodebytes
    pass;

import mimetypes
from . import orders
from . import product
from . import product_post
from . import posting
from . import res_partner
from . import meli_prorate
from . import address_lock as _meli_addr

# pdf2image es opcional - solo se usa para generar preview JPG de etiquetas PDF
PDF2IMAGE_AVAILABLE = False
try:
    from pdf2image import convert_from_bytes
    PDF2IMAGE_AVAILABLE = True
except ImportError:
    convert_from_bytes = None
    _logger.info("pdf2image no disponible - La preview de etiquetas PDF no estará habilitada")

from dateutil.parser import *
from datetime import *

from . import versions
from .versions import *


def _meli_token_key(access_token):
    """un caso: clave estable para agrupar por cuenta SIN usar el token como clave (que terminaba en full_links)."""
    return hashlib.sha256((access_token or '').encode('utf-8')).hexdigest()[:12]


def _meli_labels_view_url(record_ids, response_type):
    """un caso: link de descarga de etiquetas servido por Odoo (el token lo pone el servidor en el header)."""
    return "/meli/shipment_labels?ids=%s&response_type=%s" % (",".join(str(i) for i in record_ids), response_type)


def _meli_label_download(url, access_token, timeout=60, session=None):
    """Descarga la etiqueta con el token en el header (no en la URL) y con timeout (un caso P3).
    `session` = la de la instancia de ML (rastro del host alternativo)."""
    resp = (session or requests).get(url, headers={'Authorization': 'Bearer %s' % access_token}, timeout=timeout)
    resp.raise_for_status()
    return resp.content
# `import *` no trae los nombres con guion bajo: este guard se importa explicito [un caso]
from .versions import _meli_guard_delivery_write

# 26.394 (un caso): textos de los avisos de envío que se postean una vez por venta.
MELI_SHIP_COMPANY_OK_NOTE = "Companias Coinciden OK, Carrier, Servicio de envio y Pedido"
MELI_SHIP_NO_CARRIER_NOTE = "Sin servicio de envio o carrier."
from .meli_util import meli_instance_url, meli_instance_session
from .receiver_cost import receiver_buyer_cost, seller_collected_shipping, pack_receiver_cost, receiver_gross_cost
from .receiver_cost import sender_seller_cost, seller_cost_from_senders
from . import shipment_labels as _labels

#
#     https://www.odoo.com/fr_FR/forum/aide-1/question/solved-call-report-and-save-result-to-attachment-133244
#


#
# https://api.mercadolibre.com/shipment_labels?shipment_ids=<shipment_id>,<shipment_id>&response_type=pdf&access_token=

def meli_carrier_company_ok(carrier, company):
    """[26.348 #caso-K10] Un transportista sirve para ``company`` si es de esa compania o compartido.

    Con varias empresas, el de OTRA compania terminaba en el pedido y Odoo lo rechazaba
    ("company inconsistencies"): la venta de ML se revertia entera.
    """
    return bool(carrier) and (not company or not carrier.company_id or carrier.company_id == company)


def meli_carrier_by_name(env, name, company):
    """[26.348 #caso-K10] delivery.carrier por nombre: primero el de ``company``, despues el compartido.

    Nunca el de otra compania (antes: busqueda sin filtro, ``order company_id asc`` => ganaba la 1).
    """
    Carrier = env['delivery.carrier']
    if not name:
        return Carrier
    if company:
        found = Carrier.search([('name', '=ilike', name), ('company_id', '=', company.id)], limit=1)
        if found:
            return found
    return Carrier.search([('name', '=ilike', name), ('company_id', '=', False)], limit=1)


class mercadolibre_shipment_print(models.TransientModel):
    _name = "mercadolibre.shipment.print"
    _description = "Impresión de etiquetas"

    def __shipment_stock_picking_print(self):
        return self.shipment_print()

    def shipment_print(self, context=None, meli=None, config=None):
        context = context or self.env.context
        company = self.env.user.company_id
        if not config:
            config = company

        _logger.info( "shipment_print context: " + str(context) )
        active_ids = ('active_ids' in context and context['active_ids']) or []
        shipment_ids = []
        #check if model is stock_picking or mercadolibre.shipment
        #stock.picking > sale_id is the order, then the shipment is sale_id.meli_shipment
        active_model = context.get("active_model")
        #_logger.info( "shipment_print active_model: " + str(active_model) )

        if active_model == "stock.picking":
            shipment_ids_from_pick = []
            for spick_id in active_ids:
                spick = self.env["stock.picking"].browse(spick_id)
                sale_order = spick.sale_id
                if sale_order and sale_order.meli_shipment:
                    shipment_ids_from_pick.append(sale_order.meli_shipment.id)
            shipment_ids = shipment_ids_from_pick
            #_logger.info("stock.picking shipment_ids:"+str(shipment_ids))

        if active_model == "sale.order":
            shipment_ids_from_order = []
            for order_id in active_ids:
                sale_order = self.env["sale.order"].browse(order_id)
                if sale_order and sale_order.meli_shipment:
                    shipment_ids_from_order.append(sale_order.meli_shipment.id)
            shipment_ids = shipment_ids_from_order
            #_logger.info("sale.order shipment_ids:"+str(shipment_ids))

        shipment_obj = self.env['mercadolibre.shipment']
        warningobj = self.env['meli.warning']

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.need_login():
                return meli.redirect_login()

        #_logger.info("shipment_print")
        #_logger.info(shipment_ids)

        return self.shipment_print_report(shipment_ids=shipment_ids,meli=meli,config=config,include_ready_to_print=self.include_ready_to_print)

    def shipment_sale_order_print( self, context=None, meli=None, config=None):
        _logger.info("shipment_sale_order_print")
        context = context or self.env.context
        company = self.env.user.company_id
        if not config:
            config = company
        order_ids = ('active_ids' in context and context['active_ids']) or []
        #product_obj = self.env['product.template']
        sale_obj = self.env['sale.order']
        shipment_obj = self.env['mercadolibre.shipment']
        warningobj = self.env['meli.warning']

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.need_login():
                return meli.redirect_login()

        sep = ""
        shipment_ids= []

        for order_id in order_ids:
            #sacar la orden relacionada
            #de la orden sacar el shipping id
            sorder = sale_obj.browse(order_id)
            shipid = None
            shipment = None
            if (sorder):
                if (sorder.meli_shipment):
                    shipid = sorder.meli_shipment.id
                if ( (not shipid) and len(sorder.meli_orders) ):
                    shipment = shipment_obj.search([('shipping_id','=',sorder.meli_orders[0].shipping_id)])
                    if (shipment and shipment.status=="ready_to_ship"):
                        shipid = shipment.id
            else:
                continue;

            if (shipid):
                #shipment = shipment_obj.browse(shipid)
                #shipment.update()
                shipment_ids.append(shipid)

        return self.shipment_print_report(shipment_ids=shipment_ids,meli=meli,config=config,include_ready_to_print=self.include_ready_to_print)


    def _get_labels_urls_auto_print(self, shipment_ids=[], meli=None, config=None, include_ready_to_print=None):
        data = self._get_shipment_labels_data(
            shipment_ids=shipment_ids,
            meli=meli,
            config=config,
            include_ready_to_print=include_ready_to_print
        )

        urls = [token_data["url"] for token_data in data["by_token"].values()]

        return {
            "urls": urls,
            "print_mode": data["print_mode"],
            "count": len(urls),
        }


    def _get_shipment_labels_data(
        self,
        shipment_ids=[],
        meli=None,
        config=None,
        include_ready_to_print=None
    ):
        shipment_obj = self.env["mercadolibre.shipment"]

        # ------------------------------------------------------------
        # 1) Decide print_mode ONCE (authoritative decision)
        # ------------------------------------------------------------
        if config and "mercadolibre_shipment_print_guide_mode" in config._fields:
            resolved_print_mode = config.mercadolibre_shipment_print_guide_mode or "zpl"
        else:
            resolved_print_mode = "zpl"

        result = {
            "by_token": {},
            "shipments_status": {
                "ready": [],
                "not_ready": []
            },
            "print_mode": resolved_print_mode,
        }

        # ------------------------------------------------------------
        # 2) Iterate shipments (NO print_mode mutation here)
        # ------------------------------------------------------------
        for shipid in shipment_obj._meli_label_sorted_ids(shipment_ids):  # 26.673: por SKU
            shipment = shipment_obj.browse(shipid)

            ship_report = shipment.shipment_print(
                meli=meli,
                config=config,
                include_ready_to_print=include_ready_to_print
            )

            is_already_printed = shipment.substatus == "printed"
            has_printable_status = shipment.status in ("ready_to_ship", "shipped")
            should_include = (
                has_printable_status
                and (not is_already_printed or include_ready_to_print)
            )

            if should_include:
                atoken = ship_report.get("access_token")
                if atoken:
                    tkey = _meli_token_key(atoken)
                    result["by_token"].setdefault(
                        tkey,
                        {"shipment_ids": [], "record_ids": [], "url": None}
                    )
                    result["by_token"][tkey]["shipment_ids"].append(
                        shipment.shipping_id
                    )
                    result["by_token"][tkey]["record_ids"].append(shipment.id)
                    result["shipments_status"]["ready"].append(
                        {
                            "shipment_id": shipment.shipping_id,
                            "status": shipment.status,
                            "substatus": shipment.substatus,
                        }
                    )
            else:
                result["shipments_status"]["not_ready"].append(
                    {
                        "shipment_id": shipment.shipping_id,
                        "status": shipment.status,
                        "substatus": shipment.substatus,
                    }
                )

        # ------------------------------------------------------------
        # 3) Build FINAL MELI URLs (single source of truth)
        # ------------------------------------------------------------
        response_type = {"zpl": "zpl2", "zpl_txt": "zpl_txt"}.get(resolved_print_mode, "pdf")

        # un caso: URL de Odoo sin token (antes: api.mercadolibre.com/...&access_token=...)
        for tkey, token_data in result["by_token"].items():
            token_data["url"] = _meli_labels_view_url(token_data["record_ids"], response_type)

        return result



    def shipment_stock_picking_print(self, context=None, meli=None, config=None):
        _logger.info("shipment_stock_picking_print")
        context = context or self.env.context
        company = self.env.user.company_id
        if not config:
            config = company
        picking_ids = ('active_ids' in context and context['active_ids']) or []
        #product_obj = self.env['product.template']
        picking_obj = self.env['stock.picking']
        shipment_obj = self.env['mercadolibre.shipment']
        warningobj = self.env['meli.warning']

        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.need_login():
                return meli.redirect_login()

        sep = ""
        shipment_ids= []

        for pick_id in picking_ids:
            #sacar la orden relacionada
            #de la orden sacar el shipping id
            pick = picking_obj.browse(pick_id)
            shipid = None
            shipment = None
            if (pick and pick.sale_id):
                if (pick.sale_id.meli_shipment):
                    shipid = pick.sale_id.meli_shipment.id
                if ( (not shipid) and len(pick.sale_id.meli_orders) ):
                    shipment = shipment_obj.search([('shipping_id','=',pick.sale_id.meli_orders[0].shipping_id)])
                    if (shipment and shipment.status in ("ready_to_ship", "shipped")):
                        shipid = shipment.id
            else:
                continue;

            if (shipid):
                #shipment = shipment_obj.browse(shipid)
                #shipment.update()
                shipment_ids.append(shipid)

        return self.shipment_print_report(shipment_ids=shipment_ids,meli=meli,config=config,include_ready_to_print=self.include_ready_to_print)

    def shipment_print_report(self, shipment_ids=[], meli=None, config=None, include_ready_to_print=None):
        full_ids = ""
        reporte = ""
        sep = ""
        full_url_link_pdf = {}
        shipment_obj = self.env['mercadolibre.shipment']
        warningobj = self.env['meli.warning']

        # 26.673: el combinado sale ordenado por SKU y sin repetir envíos (dos entregas de la misma venta).
        for shipid in shipment_obj._meli_label_sorted_ids(shipment_ids):
            shipment = shipment_obj.browse(shipid)
            ship_report = shipment.shipment_print( meli=meli, config=config, include_ready_to_print=include_ready_to_print )

            # 26.673: el formato es el de la cuenta del envío (con multi-cuenta `config` llega vacío).
            print_mode = shipment._meli_label_print_mode(shipment._meli_label_config(config))

            # 26.673: ML rechaza (400) la tanda ENTERA si va un envío sin etiqueta: FULL, fuera de me2 o
            # que todavía no habilitó. Se dejan afuera del link y se informan.
            printable = bool(shipment) and shipment._meli_label_printable()
            if shipment and shipment.status == "ready_to_ship" and not printable:
                ship_report['message'] = (str(shipment.shipping_id) + " - " + (
                    "No lleva etiqueta del vendedor" if shipment.meli_label_state == 'none'
                    else "Mercado Libre todavía no habilitó la etiqueta") + " (" + str(shipment.substatus or '') + ")")

            reporte = reporte + sep + str( ship_report['message'] )

            if printable:
                # un caso: se agrupa por cuenta con un hash del token (nunca el token como clave,
                # porque este dict se guarda en full_links) y el link es de Odoo, sin token.
                atoken = ship_report['access_token']
                tkey = atoken and _meli_token_key(atoken)
                if tkey and not (tkey in full_url_link_pdf):
                    full_url_link_pdf[tkey] = { 'full_ids': '', 'comma': '', 'full_link': '', 'record_ids': [] }

                if tkey and tkey in full_url_link_pdf:
                    full_url_link_pdf[tkey]['full_ids'] += full_url_link_pdf[tkey]['comma'] + shipment.shipping_id
                    full_url_link_pdf[tkey]['comma']  = ","
                    full_url_link_pdf[tkey]['record_ids'].append(shipment.id)

                    full_url_link_pdf[tkey]['full_link'] = _meli_labels_view_url(full_url_link_pdf[tkey]['record_ids'], "pdf")
                    if (print_mode in ("zpl","zpl_txt")):
                        full_url_link_pdf[tkey]['full_link'] = _meli_labels_view_url(full_url_link_pdf[tkey]['record_ids'], "zpl_txt" if print_mode == "zpl_txt" else "zpl2")

            sep = "<br>"+"\n"

        full_links = ''
        for atoken in full_url_link_pdf:
            #_logger.info('atoken:'+str(atoken))
            full_ids+= full_url_link_pdf[atoken]['full_ids']
            full_link = full_url_link_pdf[atoken]['full_link']
            #_logger.info(full_link)
            if full_link:
                full_links+= '<a href="'+full_link+'" target="_blank"><strong><u>Descargar PDF/ZPL</u></strong></a>'

        self.full_links= json.dumps(full_url_link_pdf)
        if (full_links):
            return warningobj.info( title='Impresión de etiquetas', message="Abrir links para descargar PDF/ZPL", message_html=""+full_ids+'<br><br>'+full_links+"<br><br>Reporte de no impresas:<br>"+reporte )
        else:
            return warningobj.info( title='Impresión de etiquetas: Estas etiquetas ya fueron todas impresas.', message=reporte )


    include_ready_to_print = fields.Boolean(string="Include Ready To Print",default=False)
    full_links = fields.Text(default='{}')

    print_mode = fields.Selection(string="Modo",help="PDF o ZPL2",selection=[('pdf','PDF'),('zpl','ZPL')])
    #&savePdf=Y
    #&response_type=zpl2



class mercadolibre_shipment_update(models.TransientModel):
    _name = "mercadolibre.shipment.update"
    _description = "Actualizar datos de envio"

    def shipment_update(self, context=None, config=None, meli=None):
        context = context or self.env.context
        company = self.env.user.company_id
        if not config:
            config = company
        shipment_ids = ('active_ids' in context and context['active_ids']) or []
        #product_obj = self.env['product.template']
        shipment_obj = self.env['mercadolibre.shipment']
        warningobj = self.env['meli.warning']

        #_logger.info("shipment_update")
        #_logger.info(shipment_ids)
        #_logger.info( "shipment_update: context: "+str(context)+" meli: "+str(meli)+ " config: " +str(config) )


        for shipid in shipment_ids:
            shipment = shipment_obj.browse(shipid)
            if (shipment):
                shipment.update(meli=meli,config=config)


class mercadolibre_shipment_item(models.Model):
    _name = "mercadolibre.shipment.item"
    _description = "Item de Envio de MercadoLibre"

    shipment_id = fields.Many2one("mercadolibre.shipment",string="Shipment", index='btree_not_null')
    name = fields.Char(string='Name', index=True)
    description = fields.Char(string="Description", index=True)
    item_id = fields.Char(string="Item Id (meli id)", index=True)
    variation_id = fields.Char(string="Variation Id", index=True)
    order_id = fields.Char(string="Order Id", index=True)
    data = fields.Text(string="Full Item Data")


class mercadolibre_shipment(models.Model):
    _name = "mercadolibre.shipment"
    _description = "Envio de MercadoLibre"

    _inherit = ['portal.mixin', 'mail.thread', 'mail.activity.mixin']

    name = fields.Char(string='Name',index=True)
    site_id = fields.Char(string='Site id',index=True)
    posting_id = fields.Many2one("mercadolibre.posting",string="Posting")
    shipping_id = fields.Char(string='Envio Id',index=True)
    order_id = fields.Char(string='Order Id',index=True)
    order = fields.Many2one("mercadolibre.orders",string="Order", index='btree_not_null')
    orders = fields.Many2many("mercadolibre.orders",string="Orders (carrito)")
    shipment_items = fields.One2many("mercadolibre.shipment.item","shipment_id",string="Items")
    sale_order = fields.Many2one('sale.order',string="Sale Order",help="Pedido de venta relacionado en Odoo")

    company_id = fields.Many2one("res.company", related="order.company_id",string="Company",index=True)


    mode = fields.Char(string='Mode')
    shipping_mode = fields.Char(string='Shipping mode')

    date_created = fields.Datetime(string='Creation date')
    last_updated = fields.Datetime(string='Last updated')

    order_cost = fields.Float(string='Order Cost')
    base_cost = fields.Float(string='Base Cost')
    shipping_amount = fields.Float(string='Shipping Amount')
    shipping_cost = fields.Float(string='Shipping Cost')
    shipping_seller_cost = fields.Float(string='Shipping Seller Cost')
    shipping_list_cost = fields.Float(string='Shipping List Cost')
    shipping_receiver_cost = fields.Float(string='Shipping Receiver Cost',
        help='Costo del envío a cargo del comprador (receiver.cost de /shipments/{id}/costs). '
             'Para órdenes pack/ME2 donde el flete no viene en payment.shipping_amount ni en shipping_option.cost.')
    promoted_amount = fields.Float(string='Promoted amount')

    #state = fields.Selection(string="State",)
    status = fields.Char(string="Status",index=True)
    substatus = fields.Char(string="Sub Status",index=True)
    status_history = fields.Text(string="status_history",index=True)
    tracking_number = fields.Char(string="Tracking number",index=True)
    tracking_method = fields.Char(string="Tracking method",index=True)
    comments = fields.Char(string="Tracking Custom Comments")


    date_first_printed = fields.Datetime(string='First Printed date',index=True)

    receiver_id = fields.Char(string='Receiver Id',index=True)
    receiver_address_id = fields.Char('Receiver address id')
    receiver_address_phone = fields.Char('Phone')
    receiver_address_name = fields.Char('Nombre')
    receiver_address_comment = fields.Char('Comment')

    receiver_address_line = fields.Char('Receiver Address Line')
    receiver_street_name = fields.Char('Calle')
    receiver_street_number = fields.Char('Nro')
    receiver_city = fields.Char('Ciudad')
    receiver_city_code = fields.Char(string='Codigo Ciudad')
    receiver_neighborhood = fields.Char('Barrio')
    receiver_municipality = fields.Char('Municipio')
    receiver_state = fields.Char('Estado')
    receiver_state_code = fields.Char('Estado ID')
    receiver_state_id = fields.Many2one('res.country.state',string='State')
    receiver_zip_code = fields.Char(string='Zip Code')

    receiver_country = fields.Char('Pais')
    receiver_country_code = fields.Char('Código Pais')
    receiver_country_id = fields.Many2one('res.country',string='Country')
    receiver_latitude = fields.Char('Latitud')
    receiver_longitude = fields.Char('Longitud')

    sender_id = fields.Char(string='Sender Id',index=True)
    sender_address_id = fields.Char('Sender Address Id')
    sender_address_line = fields.Char('Sender Address Line')
    sender_address_comment = fields.Text('Sender Address Comment')

    sender_street_name = fields.Char('Sender Address Street Name')
    sender_street_number = fields.Char('Sender Address Street Number')
    sender_city = fields.Char('Sender Address City')
    sender_state = fields.Char('Sender Address State')
    sender_country = fields.Char('Sender Address Country')
    sender_latitude = fields.Char('Sender Address Latitude')
    sender_longitude = fields.Char('Sender Address Longitude')

    logistic_type = fields.Char('Logistic type',index=True)

    # Lead time / Delivery estimates (from /shipments/{id} lead_time object)
    shipping_method_id = fields.Char(string='Shipping Method ID')
    shipping_method_type = fields.Char(string='Shipping Method Type')  # standard, express
    shipping_method_name = fields.Char(string='Shipping Method Name')
    shipping_method_deliver_to = fields.Char(string='Deliver To')  # address, agency
    service_id = fields.Char(string='Service ID')
    cost_type = fields.Char(string='Cost Type')  # free, charged, partially_free

    estimated_delivery_date = fields.Datetime(string='Estimated Delivery Date')
    estimated_delivery_type = fields.Char(string='Estimated Delivery Type')  # known, unknown, known_frame
    estimated_delivery_shipping = fields.Integer(string='Estimated Shipping Time')
    estimated_delivery_handling = fields.Integer(string='Estimated Handling Time')
    estimated_delivery_unit = fields.Char(string='Estimated Delivery Unit')  # hour
    estimated_delivery_offset_date = fields.Datetime(string='Estimated Delivery Offset Date')
    estimated_handling_limit = fields.Datetime(string='Estimated Handling Limit')
    estimated_delivery_extended = fields.Datetime(string='Estimated Delivery Extended')
    estimated_delivery_limit = fields.Datetime(string='Estimated Delivery Limit')
    estimated_delivery_final = fields.Datetime(string='Estimated Delivery Final')
    estimated_buffering_date = fields.Date(string='Buffering Date', help='Fecha límite para despachar (self_service: hasta cuándo llevar el paquete a la agencia). ML lo expresa como DÍA calendario.')
    estimated_schedule_limit = fields.Datetime(string='Estimated Schedule Limit', help='Límite de horario programado')
    estimated_pay_before = fields.Datetime(string='Pay Before', help='Pagar antes de esta fecha para asegurar la entrega estimada')
    pickup_promise_from = fields.Datetime(string='Pickup Promise From', help='Inicio del rango de retiro por el transportista')
    pickup_promise_to = fields.Datetime(string='Pickup Promise To', help='Fin del rango de retiro por el transportista')
    desired_promised_delivery = fields.Datetime(string='Desired Promised Delivery', help='Fecha de entrega prometida deseada')
    delay = fields.Char(string='Delay')

    # Status history (JSON text)
    status_history_json = fields.Text(string='Status History JSON')

    # Status history dates (parsed from status_history object)
    date_handling = fields.Datetime(string='Fecha preparación', help='Fecha en que se empezó a preparar el envío')
    date_ready_to_ship = fields.Datetime(string='Fecha listo para enviar', help='Fecha en que el envío quedó listo para despachar')
    date_shipped = fields.Datetime(string='Fecha despachado', help='Fecha en que el envío fue despachado')
    date_delivered = fields.Datetime(string='Fecha entregado', help='Fecha en que el envío fue entregado al comprador')
    date_first_visit = fields.Datetime(string='Fecha primera visita', help='Fecha de la primera visita de entrega')
    date_not_delivered = fields.Datetime(string='Fecha no entregado', help='Fecha en que se registró como no entregado')
    date_returned = fields.Datetime(string='Fecha devuelto', help='Fecha en que el envío fue devuelto')
    date_cancelled = fields.Datetime(string='Fecha cancelado', help='Fecha en que el envío fue cancelado')

    pdf_link = fields.Char('Pdf link')
    pdf_file = fields.Binary(string='Pdf File',attachment=True)
    pdf_filename = fields.Char(string='Pdf Filename')
    pdfimage_file = fields.Binary(string='Pdf Image File',attachment=True)
    pdfimage_filename = fields.Char(string='Pdf Image Filename')

    seller_id = fields.Many2one("res.users",string="Seller",index=True)

    pack_order = fields.Boolean(string="Carrito de compra")

    _unique_shipping_id = versions.UniqueIndex('shipping_id', message='Meli Shipping id already exists!')
    _sql_constraints = versions.sql_constraints_if_no_unique_index([
        ('unique_shipping_id', 'shipping_id', 'Meli Shipping id already exists!'),
    ])

    # ------------------------------------------------------------------ #
    #  Computed: estado del límite de despacho respecto al momento actual  #
    # ------------------------------------------------------------------ #
    handling_limit_status = fields.Selection([
        ('none',    'Sin fecha límite'),
        ('ok',      'En plazo'),
        ('urgent',  'Urgente (< 4 h)'),
        ('overdue', 'Vencido'),
    ], compute='_compute_handling_limit_status', store=False,
       string="Estado límite despacho")

    @api.depends('estimated_handling_limit', 'estimated_buffering_date')
    def _compute_handling_limit_status(self):
        now = fields.Datetime.now()
        for rec in self:
            # estimated_buffering_date es un DÍA (fields.Date) → comparar al FIN
            # del día para no romper el < contra 'now' (Datetime).
            if rec.estimated_handling_limit:
                ehl = rec.estimated_handling_limit
            elif rec.estimated_buffering_date:
                ehl = datetime.combine(rec.estimated_buffering_date, time.max)
            else:
                ehl = None
            if not ehl:
                rec.handling_limit_status = 'none'
            elif ehl < now:
                rec.handling_limit_status = 'overdue'
            elif ehl < now + timedelta(hours=4):
                rec.handling_limit_status = 'urgent'
            else:
                rec.handling_limit_status = 'ok'

    # ------------------------------------------------------------------ #
    #  26.673: SKU del envío y estado de la etiqueta (ver shipment_labels.py)
    # ------------------------------------------------------------------ #
    meli_sku = fields.Char(
        string="SKU", compute='_compute_meli_sku', store=True, index=True, copy=False,
        help="SKU de los productos del paquete. Con varios productos, la lista ordenada: así los envíos del "
             "mismo producto quedan juntos y los paquetes mixtos aparte.")
    meli_label_downloaded_date = fields.Datetime(
        string="Etiqueta bajada por Odoo", copy=False, readonly=True,
        help="Odoo bajó la etiqueta cuando Mercado Libre la tenía sin imprimir. Para Mercado Libre eso ya "
             "cuenta como impresa; para Odoo sigue pendiente hasta que una persona la abra.")
    meli_label_opened_date = fields.Datetime(
        string="Etiqueta abierta para imprimir", copy=False, readonly=True,
        help="Una persona abrió el archivo de etiquetas de «Imprimir Guías», o la marcó como impresa.")
    meli_label_state = fields.Selection(
        _labels.LABEL_STATES, string="Etiqueta", compute='_compute_meli_label_state',
        search='_search_meli_label_state',
        help="Según el último dato del envío traído de Mercado Libre.")

    @api.depends('orders.order_items.product_id', 'orders.order_items.seller_sku',
                 'orders.order_items.seller_custom_field', 'orders.order_items.order_item_id',
                 'order.order_items.product_id', 'order.order_items.seller_sku',
                 'order.order_items.seller_custom_field', 'order.order_items.order_item_id')
    def _compute_meli_sku(self):
        # No depende de product.default_code a propósito: renombrar un SKU no recalcula todo el histórico.
        for rec in self:
            sku = _labels.join_skus(
                _labels.item_sku(i.product_id.default_code, i.seller_sku, i.seller_custom_field,
                                 i.order_item_id, i.order_item_variation_id)
                for i in (rec.orders | rec.order).order_items)
            # Se asigna sólo si cambió: cada re-importación reescribe los ítems con lo mismo, y un UPDATE
            # de más sobre el envío choca con los otros crons.
            if (rec.meli_sku or False) != sku:
                rec.meli_sku = sku

    @api.depends('status', 'substatus', 'logistic_type', 'mode', 'date_first_printed',
                 'meli_label_downloaded_date', 'meli_label_opened_date')
    def _compute_meli_label_state(self):
        for rec in self:
            rec.meli_label_state = _labels.label_state(
                rec.status, rec.substatus, rec.logistic_type, rec.mode, rec.date_first_printed,
                rec.meli_label_downloaded_date, rec.meli_label_opened_date)

    def _search_meli_label_state(self, operator, value):
        return _labels.label_state_search(operator, value)

    def _meli_label_printable(self):
        """ML entrega (o vuelve a entregar) la etiqueta de este envío."""
        self.ensure_one()
        return (self.status == 'ready_to_ship' and self.logistic_type != 'fulfillment'
                and (self.mode or 'me2') == 'me2' and (self.substatus or '') not in _labels.LABEL_NOT_YET)

    def _meli_label_config(self, config=None):
        """Configuración que manda para la etiqueta. meli_oerp_multiple devuelve la de la cuenta."""
        return config or self.env.user.company_id

    @api.model
    def _meli_label_sorted_ids(self, ids):
        """Ids sin repetir, ordenados por SKU (sin SKU al final); a igual SKU, el más viejo primero."""
        ships = self.browse(list(dict.fromkeys(ids)))
        return ships.sorted(key=lambda s: (not s.meli_sku, s.meli_sku or '', s.date_created or datetime.max, s.id)).ids

    def _meli_label_mark_opened(self):
        ships = self.sudo().filtered(lambda s: not s.meli_label_opened_date)
        if ships:
            ships.write({'meli_label_opened_date': fields.Datetime.now()})

    def action_meli_label_mark_printed(self):
        """Acción masiva: la etiqueta ya está en papel (se imprimió por otro lado)."""
        self.filtered(lambda s: s.meli_label_state == 'pending')._meli_label_mark_opened()

    def action_meli_label_unmark_printed(self):
        """Acción masiva: deshace la marca. Vuelve a pendiente lo que siga sin despachar."""
        for ship in self.sudo().filtered('meli_label_opened_date'):
            vals = {'meli_label_opened_date': False}
            if not ship.meli_label_downloaded_date and ship.substatus != 'ready_to_print':
                vals['meli_label_downloaded_date'] = ship.meli_label_opened_date
            ship.write(vals)

    # ------------------------------------------------------------------ #
    #  Gate: ¿se puede imprimir la etiqueta?                              #
    # ------------------------------------------------------------------ #
    def can_print_label(self):
        """Returns (can_print: bool, reason: str).
        Fulfillment orders are managed by ML; all others require ready_to_ship.
        estimated_handling_limit is a dispatch DEADLINE, not a printing gate.
        """
        if self.logistic_type == 'fulfillment':
            return False, "ME Full (Fulfillment): ML gestiona el envío, no se imprime etiqueta."
        if self.status not in ('ready_to_ship', 'shipped'):
            return False, "El envío aún no está listo para despachar (estado: %s)." % (self.status or 'sin estado')
        return True, ""

    # ------------------------------------------------------------------ #
    #  Chatter: notificar cambios en el límite de despacho                #
    # ------------------------------------------------------------------ #
    def write(self, vals):
        old_limit = {r.id: r.estimated_handling_limit for r in self}
        res = super().write(vals)
        if 'estimated_handling_limit' in vals:
            for rec in self:
                new_val = rec.estimated_handling_limit
                old_val = old_limit.get(rec.id)
                if new_val == old_val:
                    continue
                sorder = rec.sale_order
                if not sorder:
                    continue
                if new_val:
                    # Odoo Datetime → string local para el mensaje
                    limit_str = fields.Datetime.to_string(new_val)
                    if old_val:
                        body = "📦 <b>Límite de despacho ML actualizado:</b> %s → %s" % (
                            fields.Datetime.to_string(old_val), limit_str)
                    else:
                        body = "📦 <b>Límite de despacho ML:</b> %s (tipo logístico: %s)" % (
                            limit_str, rec.logistic_type or 'no especificado')
                else:
                    body = "📦 Límite de despacho ML eliminado."
                try:
                    sorder.message_post(body=body)
                    for picking in sorder.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel')):
                        picking.message_post(body=body)
                except Exception:
                    pass
        return res

    def create_shipment( self ):
        return {}

    def _meli_sync_picking_tracking( self, sorder ):
        """Copia el nro de seguimiento de ML al 'Numero de rastreo' de las entregas.

        Vive aparte porque tiene que correr TAMBIEN con la orden bloqueada. El
        tracking lo asigna MercadoLibre DESPUES de que la orden se confirma (igual
        que shipping_seller_cost), asi que si solo se escribe en el camino de orden
        editable, en la practica no se escribe casi nunca: medido en un cliente,
        118 de 120 ordenes ML quedaron con el picking sin tracking, y las 2 que si
        lo tenian eran justo las unicas con locked=False.

        Escribir carrier_tracking_ref en el stock.picking NO es un cambio
        estructural de la orden: el picking no esta bloqueado.

        El filtro va por picking_type_id.code, no por el nombre: buscar 'OUT' en
        el name depende de la secuencia y se rompe con secuencias renombradas o
        localizadas.
        """
        if not sorder or not sorder.id:
            return 0
        tracking = self.tracking_number
        if not tracking:
            return 0
        pickings = self.env["stock.picking"].search([
            ('sale_id', '=', sorder.id),
            ('picking_type_id.code', '=', 'outgoing'),
        ])
        updated = 0
        for st_pick in pickings:
            if st_pick.carrier_tracking_ref != tracking:
                st_pick.carrier_tracking_ref = tracking
                updated += 1
        return updated

    def _meli_pack_receiver_cost(self, meli, ship_id, rcosts, seller_id=None):
        """[#caso-K02/#caso-K21/#caso-K22] Flete del comprador que COBRO el vendedor (shipping_receiver_cost).

        Un GET a MercadoPago (/v1/payments/search?external_reference=<envio>, token en el header,
        timeout corto) y SOLO si /costs trae receiver.cost > 0. Corre antes de escribir el envio y no
        escribe nada. Si la consulta falla, NO se asume: queda el valor que el envio ya tenia (o, si es
        nuevo, el criterio anterior) y queda en el log."""
        if receiver_gross_cost(rcosts) <= 0.0:
            return 0.0
        collected = None
        token = getattr(meli, 'access_token', None)
        if token and token != "PASIVA":
            try:
                resp = requests.get("https://api.mercadopago.com/v1/payments/search",
                                    params={'external_reference': str(ship_id)},
                                    headers={'Authorization': 'Bearer %s' % token, 'Accept': 'application/json'},
                                    timeout=10)
                if resp is not None and resp.status_code == 200:
                    # 26.342 (caso-K22): sólo los pagos que COBRA el vendedor (no los que paga él).
                    collected = seller_collected_shipping(resp.json(), ship_id, seller_id=seller_id)
                else:
                    _logger.warning("MELI envio %s: consulta MP del flete cobrado devolvio %s; no se asume nada",
                                    ship_id, getattr(resp, 'status_code', None))
            except Exception as e:
                _logger.warning("MELI envio %s: consulta MP del flete cobrado fallo (%s); no se asume nada", ship_id, e)
        previous = None
        if collected is None:
            self.env.cr.execute("SELECT shipping_receiver_cost FROM mercadolibre_shipment WHERE shipping_id=%s LIMIT 1",
                                (str(ship_id),))
            row = self.env.cr.fetchone()
            previous = row[0] if row else None
            _logger.warning("MELI envio %s: shipping_receiver_cost sin dato de cobro, queda %s",
                            ship_id, previous if previous is not None else 'el criterio anterior')
        return pack_receiver_cost(rcosts, collected, previous)

    def _meli_buyer_shipping_amount(self, order=None, config=None):
        """un caso - Flete que paga el COMPRADOR segun MercadoLibre (>= 0). Sin red.

        Es el monto de la linea de envio de la venta, y el mismo numero que usa
        sale.order._meli_shipping_missing_in_paid para el importe a facturar.
        - mercadolibre_use_payment_shipping_amount = True (default): el shipping_amount
          de los pagos aprobados (MercadoPago) — lo efectivamente cobrado como envio.
        - = False: shipping_option.cost del envio (costo para el comprador; list_cost es
          el costo lleno).
        - En ambos, si eso da 0: receiver.cost de /shipments/{id}/costs NETO de lo que
          cubre el vendedor (receiver_buyer_cost: envio gratis subsidiado => 0, un cliente).
        Nunca se deduce comparando contra paid_amount."""
        self.ensure_one()
        use_payment = True
        if config and "mercadolibre_use_payment_shipping_amount" in config._fields:
            use_payment = config.mercadolibre_use_payment_shipping_amount
        amount = 0.0
        if use_payment:
            amount = (order and order.payments_shipment_amount) or 0.0
        else:
            amount = self.shipping_cost or 0.0
        if not amount and self.shipping_receiver_cost:
            amount = self.shipping_receiver_cost
        return max(float(amount or 0.0), 0.0)

    def _meli_find_shipping_product(self, ship_name, mode, company, company_domain):
        """Producto de servicio de envio EXISTENTE para ``ship_name`` (vacio si no hay).

        [26.291 #caso-K20] Orden de busqueda, para no crear un producto nuevo por venta:
          1. activos, por referencia (ENVIO-ME1 / ENVIO / el nombre) y por nombre;
          2. el producto del transportista de ese nombre (mapeo o delivery.carrier):
             es el que la linea de envio termina usando;
          3. los mismos criterios del paso 1 entre los ARCHIVADOS.
        El paso 1 conserva el comportamiento anterior cuando hay un activo.
        """
        product_obj = self.env['product.product']
        if mode == "me1":
            domains = [[('default_code', 'ilike', 'ENVIO-ME1')],
                       [('name', '=', ship_name), ('type', '=', 'service')]]
        else:
            domains = [[('default_code', 'ilike', 'ENVIO')],
                       ['|', '|', ('default_code', '=', 'ENVIO'),
                        ('default_code', '=', ship_name),
                        ('name', '=', ship_name)]]

        def _search(domain, archived=False):
            obj = product_obj.with_context(active_test=False) if archived else product_obj
            return obj.search(domain + company_domain, order="company_id asc", limit=1)

        for domain in domains:
            found = _search(domain)
            if found:
                return found

        if ship_name:
            carrier = self.env['delivery.carrier']
            if 'meli_oerp.carrier.mapping' in self.env:
                mapping = self.env['meli_oerp.carrier.mapping'].search(
                    [('meli_name', '=ilike', ship_name),
                     '|', ('company_id', '=', company.id), ('company_id', '=', False)], limit=1)
                if mapping and mapping.carrier_id and mapping.carrier_id.active \
                        and meli_carrier_company_ok(mapping.carrier_id, company):
                    carrier = mapping.carrier_id
            if not carrier:
                # [26.348 #caso-K10] de la compania o compartido, nunca el de otra compania
                carrier = meli_carrier_by_name(self.env, ship_name, company)
            if carrier and carrier.product_id:
                return carrier.product_id

        for domain in domains:
            found = _search(domain, archived=True)
            if found:
                return found
        return product_obj

    def _meli_fill_seller_cost_from_senders( self, order, senders_cost ):
        """[26.483] shipping_seller_cost desde /shipments/{id}/costs senders[].cost.

        Hasta 26.482 salia SOLO de los cargos de envio del cobro MP; en ciertas ventas ML no los pone
        ahi y el seller cost quedaba en 0 (margen mal). Sin red: `senders_cost` viene del /costs que
        fetch_shipment ya bajo. El cobro manda: si alguna orden ML del envio (pack) ya trae cargo de
        envio del cobro, la orden no se toca (coinciden; nunca se suman). Nunca pisa valores > 0.
        Venta: si quedo en 0 (el cobro de otra orden del pack la reescribe), toma la del envio."""
        for shipment in self:
            if not order:
                continue
            ship_id = order.shipping_id or shipment.shipping_id
            dom = [('shipping_id', '=', ship_id)] if ship_id else [('id', '=', order.id)]
            if order.company_id:
                dom.append(('company_id', '=', order.company_id.id))
            pay_cost = sum((self.env['mercadolibre.orders'].search(dom) | order).mapped('shipping_seller_cost'))
            value = seller_cost_from_senders(pay_cost, senders_cost)
            if value is not None:
                order.shipping_seller_cost = value
                if not shipment.shipping_seller_cost:
                    shipment.shipping_seller_cost = value
                _logger.info("MELI: seller cost de envio %s desde /costs senders: %.2f (el cobro no trae cargo de envio)",
                             ship_id, value)
            sorder = shipment.sale_order or order.sale_order
            if sorder and not sorder.meli_shipping_seller_cost and shipment.shipping_seller_cost:
                sorder.meli_shipping_seller_cost = shipment.shipping_seller_cost

    def _update_sale_order_shipping_info( self, order, meli=None, config=None ):

        company = (config and 'company_id' in config._fields and config.company_id) or ("company_id" in self._fields and self.company_id) or self.env.user.company_id
        company_domain = ['|',('company_id','=',False),('company_id','=',company.id)]
        company_only_domain = [('company_id','=',company.id)]
        company_domain = company_only_domain
        product_tpl = self.env['product.template']
        product_obj = self.env['product.product']
        saleorderline_obj = self.env['sale.order.line']

        for shipment in self:
            #_logger.info("_update_sale_order_shipping_info")
            sorder = shipment.sale_order

            if (sorder and sorder.meli_update_forbidden):
                meli_log_update_forbidden(_logger, sorder, " (envio)")  # 26.309 (caso-K02): WARNING una vez
                return {'error': 'Forbidden to update sale order by meli_oerp', 'meli_update_forbidden': True}

            if (sorder.state in ['done']) or ("locked" in sorder._fields and sorder.locked):
                # Order is locked/done: skip structural changes (carrier, delivery line
                # creation, address sync) but still update purchase_price on the existing
                # delivery line.  shipping_seller_cost often arrives after the order is
                # already confirmed, and without this the margin stays at 0.
                try:
                    # [#caso-K64 cliente K, 26.350] el flete puede NO imputarse como coste (ver versions.py).
                    impute_ship_cost = meli_shipping_cost_as_purchase_price(config)
                    ship_cost_for_pp = (
                        shipment.shipping_seller_cost
                        or (sorder and sorder.meli_shipping_seller_cost)
                        or shipment.shipping_list_cost
                        or 0.0
                    ) if impute_ship_cost else 0.0
                    if not impute_ship_cost:
                        # Limpiar el coste que pudo haber quedado de antes de apagar el flag.
                        delivery_line = get_delivery_line(sorder)
                        if delivery_line and 'purchase_price' in delivery_line._fields and delivery_line.purchase_price:
                            delivery_line.purchase_price = 0.0
                    elif ship_cost_for_pp:
                        delivery_line = get_delivery_line(sorder)
                        if delivery_line and 'purchase_price' in delivery_line._fields:
                            product = delivery_line.product_id
                            new_pp = sorder._ml_get_purchase_price_from_amount(
                                product=product,
                                amount=ship_cost_for_pp,
                                amount_type="tax_included",
                                quantity=1.0)
                            if not delivery_line.purchase_price or abs(delivery_line.purchase_price - new_pp) > 0.01:
                                delivery_line.purchase_price = new_pp
                except Exception as e:
                    _logger.warning("purchase_price update on locked order %s failed: %s", sorder.name, e)
                # El tracking de ML llega despues de confirmar la orden. No es un cambio
                # estructural de la orden (se escribe en el picking), asi que se sincroniza
                # igual que purchase_price aunque el pedido este bloqueado.
                try:
                    shipment._meli_sync_picking_tracking(sorder)
                except Exception as e:
                    _logger.warning("tracking sync on locked order %s failed: %s", sorder.name, e)
                continue;

            if (not sorder or not order):
                continue;

            including_shipping_cost = "mercadolibre_including_shipping_cost" in config._fields and config.mercadolibre_including_shipping_cost
            including_shipping_cost = including_shipping_cost or "always"

            sorder.meli_shipping_cost = shipment.shipping_cost
            #sorder.meli_shipping_seller_cost = shipment.shipping_seller_cost
            sorder.meli_shipping_list_cost = shipment.shipping_list_cost
            sorder.meli_shipment_logistic_type = shipment.logistic_type or shipment.mode

            order.shipping_cost = shipment.shipping_cost
            #order.shipping_seller_cost = shipment.shipping_seller_cost
            order.shipping_list_cost = shipment.shipping_list_cost
            order.shipment_logistic_type = shipment.logistic_type or shipment.mode

            if (sorder.partner_shipping_id):
                partner_shipping_id = sorder.partner_shipping_id
                # [#caso-K03 cliente A] no se pisa la direccion si la entrega del pedido se cambio a mano o si el
                # contacto se edito a mano (huella distinta de la ultima que escribio la sincronizacion)
                if (partner_shipping_id and "meli_update_forbidden" in partner_shipping_id._fields and not partner_shipping_id.meli_update_forbidden):
                    if sorder._meli_address_locked('partner_shipping_id'):
                        _logger.info("MELI #caso-K03 SO %s: contacto de entrega id=%s fijado/editado a mano, no se actualiza desde ML",
                                     sorder.name, partner_shipping_id.id)
                    else:
                        _ship_addr = {
                            'street': shipment.receiver_address_line,
                            # [26.671] sin el relleno «0,0» / «Referencia: 0,0» que agrega ML
                            'street2': _meli_addr.clean_address_comment(shipment.receiver_address_comment),
                            'city': shipment.receiver_city,
                        }
                        if shipment.receiver_address_phone and not ("XXXX" in shipment.receiver_address_phone):
                            # [#caso-K17] phone Y mobile (sin pisar un mobile cargado a mano)
                            _ship_addr.update(self.env['mercadolibre.orders']._meli_phone_mobile_vals(
                                shipment.receiver_address_phone, partner_shipping_id ))
                        if any((partner_shipping_id[k] or False) != (v or False) for k, v in _ship_addr.items()):
                            partner_shipping_id.write(_ship_addr)
                        partner_shipping_id._meli_address_mark_synced()
                #sorder.partner_id.state = ships.receiver_state

            ship_name = shipment.tracking_method or (shipment.mode=="me1" and "ME1 - zip") or (shipment.mode=="custom" and "Personalizado")  or (shipment.logistic_type=="self_service" and "Personalizado MFlex")


            if not ship_name or len(ship_name)==0:
                continue;

            ship_default_code = (shipment.mode=="me1" and 'ENVIO-ME1') or ship_name

            # [26.291 #caso-K20] reutilizar el servicio de envio aunque este ARCHIVADO o con la
            # referencia interna cambiada (p.ej. product_sequence): antes se creaba uno nuevo
            # por cada pasada del cron, y ese producto ni siquiera se usaba en la linea.
            # [26.348 #caso-K10] el transportista tiene que ser de la compania del PEDIDO
            # (o compartido): es la que Odoo controla al asignarlo a la venta.
            ship_company = sorder.company_id or company

            product_shipping_id = shipment._meli_find_shipping_product(
                ship_name, shipment.mode, ship_company, company_domain)

            if len(product_shipping_id):
                #_logger.info("_update_sale_order_shipping_info ")
                product_shipping_id = product_shipping_id[0]
            else:
                product_shipping_id = None
                # categ_id is NOT NULL on product.template; resolve a safe
                # default (the standard "All" category) before creating the
                # shipping service product, falling back to any existing
                # category or creating one if none exist.
                default_categ = self.env.ref('product.product_category_all', raise_if_not_found=False)
                if not default_categ:
                    default_categ = self.env['product.category'].search([], limit=1)
                if not default_categ:
                    default_categ = self.env['product.category'].create({'name': 'All'})
                ship_prod = {
                    "name": ship_name,
                    "default_code": ship_default_code,
                    "type": "service",
                    #"taxes_id": None
                    "categ_id": default_categ.id,
                    "company_id": company.id
                }
                #_logger.info(ship_prod)
                product_shipping_tpl = product_tpl.create((ship_prod))
                if (product_shipping_tpl):
                    product_shipping_id = product_shipping_tpl.product_variant_ids[0]
            #_logger.info(product_shipping_id)

            if (not product_shipping_id):
                #_logger.info('Failed to create shipping product service')
                continue

            #CO
            if "enable_charges" in product_shipping_id._fields:
                product_shipping_id.enable_charges = True

            ship_carrier = {
                "name": ship_name,
                "company_id": ship_company.id,
            }
            ship_carrier["product_id"] = product_shipping_id.id

            # 1) Buscar en tabla de mapeo meli_oerp.carrier.mapping
            ship_carrier_id = self.env["meli_oerp.carrier.mapping"].resolve_carrier(
                meli_name=ship_name,
                company=ship_company,
                product_shipping_id=product_shipping_id,
            )
            if ship_carrier_id and not meli_carrier_company_ok(ship_carrier_id, ship_company):
                ship_carrier_id = self.env["delivery.carrier"]

            # 2) Fallback: buscar delivery.carrier por nombre
            #    [26.348 #caso-K10] de la compania del pedido o compartido; antes, sin filtro,
            #    ganaba el de la compania 1 y la venta de otra compania se revertia entera.
            if not ship_carrier_id:
                ship_carrier_id = meli_carrier_by_name(self.env, ship_carrier['name'], ship_company)

            # 3) Último recurso: crear carrier nuevo (en la compania del pedido)
            if not ship_carrier_id:
                ship_carrier_id = self.env["delivery.carrier"].create(ship_carrier)

            # Respetar el producto del carrier mapeado. La tabla de mapeo existe
            # para REUTILIZAR carriers ya configurados sin duplicar: si el carrier
            # resuelto (p.ej. Flex desde el mapeo) YA tiene producto, se conserva.
            # Solo se le asigna el servicio de envío resuelto por nombre cuando el
            # carrier todavía no tiene producto (recién creado o sin configurar).
            if ship_carrier_id and product_shipping_id and not ship_carrier_id.product_id:
                try:
                    ship_carrier_id.product_id = product_shipping_id
                except Exception as e:
                    _logger.warning("No se pudo asignar product_id al carrier %s: %s", ship_carrier_id.name, e)

            # De acá en más usar el producto EFECTIVO del carrier: la línea de envío
            # nativa toma el producto de carrier_id.product_id (ver set_delivery_line/
            # get_delivery_line en versions.py), así que el precio, el chequeo de
            # compañía y el coste quedan consistentes con el carrier mapeado.
            if ship_carrier_id and ship_carrier_id.product_id:
                product_shipping_id = ship_carrier_id.product_id

            all_company_ok = False
            if ship_carrier_id and product_shipping_id:
                all_company_ok = ship_carrier_id.company_id == sorder.company_id and product_shipping_id.company_id == sorder.company_id
                # 26.394 (un caso): antes se posteaba con message_post directo (saltaba
                # mercadolibre_notification_mode), aunque las compañías NO coincidieran, y la
                # guarda recorría el chatter entero. Ahora: sólo si coinciden, una vez por venta
                # (once_key + guarda de legado para ventas viejas sin marca) y respetando el modo.
                if all_company_ok:
                    meli_message_post(sorder, MELI_SHIP_COMPANY_OK_NOTE, config=config,
                                      once_key="ship-company-ok-%s" % sorder.id,
                                      legacy_text=MELI_SHIP_COMPANY_OK_NOTE, routine=True)

                if all_company_ok == False:
                    #try and check to set or change products and carriers
                    if not ship_carrier_id or not product_shipping_id:
                        message_str_error = str("Companias no coinciden en Carrier, Servicio y Orden")
                        message_str_error+= str("\n")
                        message_str_error+= str( ( ship_carrier_id and str(ship_carrier_id.company_id or "Carrier sin Empresa") ) or "Sin Carrier" )
                        message_str_error+= str("\n")
                        message_str_error+= str( (product_shipping_id and str(product_shipping_id.company_id or "Servicio de envio sin Empresa")) or "Sin servicio de envio" )
                        sorder.message_post(body=message_str_error)
            else:
                # 26.394 (un caso): se posteaba en CADA sincronización. Una vez por venta y por modo.
                meli_message_post(sorder, MELI_SHIP_NO_CARRIER_NOTE, config=config,
                                  once_key="ship-no-carrier-%s" % sorder.id,
                                  legacy_text=MELI_SHIP_NO_CARRIER_NOTE)




            shipment._meli_sync_picking_tracking(sorder)

            # Actualizar nombre del sale.order con nro de seguimiento o ID envío
            # Solo si la cuenta tiene mercadolibre_so_name_tracking activado.
            # Antes de f943fcd este bloque no existia; se agregó sin el gate
            # causando rename incondicional de todas las órdenes.
            _so_name_tracking = (
                config
                and 'mercadolibre_so_name_tracking' in config._fields
                and config.mercadolibre_so_name_tracking
            )
            if sorder and _so_name_tracking:
                base_name = (sorder.name or "").split(" | ")[0]
                if shipment.tracking_number:
                    sorder.name = base_name + " | " + str(shipment.tracking_number)
                elif shipment.shipping_id:
                    sorder.name = base_name + " | " + str(shipment.shipping_id)

            if (shipment.tracking_method == "MEL Distribution"):
                #_logger.info('MEL Distribution, not adding to order')
                pass;
                #continue

            mercadolibre_use_payment_shipping_amount = True
            if (config and "mercadolibre_use_payment_shipping_amount" in config._fields):
                mercadolibre_use_payment_shipping_amount = config.mercadolibre_use_payment_shipping_amount

            # Chequeo final: asegurar que los pagos tengan shipping_amount cargado
            # ANTES de calcular la línea de envío. Si el fetch a MercadoPago falló en
            # la primera pasada del import, payments_shipment_amount queda en 0 y la
            # línea saldría en 0 hasta un 'Actualizar' manual; esto lo recupera en la
            # misma pasada (solo re-consulta MP si está en 0).
            if order and not order.payments_shipment_amount:
                order._ensure_payment_shipping_amounts(meli=meli, config=config)
                order.invalidate_recordset(['payments_shipment_amount'])

            # un caso: el flete de la linea = lo que PAGA EL COMPRADOR segun ML (ver
            # _meli_buyer_shipping_amount). Mismo origen que antes, ahora en un solo lugar
            # para que meli_amount_to_invoice use exactamente el mismo numero.
            del_price = shipment._meli_buyer_shipping_amount(order, config=config)

            # [caso de un cliente] Criterio confirmado por el cliente el 20-ago-2026: la linea de
            # MercadoEnvios lleva el importe que ML INFORMA como pagado por el comprador,
            # aunque el calculo interno del conector no lo devuelva al crear la venta.
            # Las 5 condiciones (opt-in, pedido no cancelado, informado > 0, pago cargado y
            # hueco de la venta == flete informado) estan en
            # versions.meli_informed_shipping_amount(). Devuelve 0.0 = 'no forzar' y todo
            # el flujo de abajo sigue exactamente igual que hoy.
            _ml_forced_ship = meli_informed_shipping_amount(sorder, config=config)
            if _ml_forced_ship:
                if abs(float(del_price or 0.0) - _ml_forced_ship) > 0.01:
                    _logger.info(
                        "MELI %s: se usa el flete informado por ML %.2f en lugar del "
                        "calculado %.2f.", sorder.name, _ml_forced_ship, float(del_price or 0.0))
                del_price = _ml_forced_ship

            delivery_price = ml_product_price_conversion( self, product_related_obj=product_shipping_id, price=del_price, config=config,
                                                taxes=meli_predict_line_taxes(product_shipping_id, sorder, ml_line=False) ),
            if type(delivery_price)==tuple and len(delivery_price):
                delivery_price = delivery_price[0]

            conflict = abs( sorder.meli_paid_amount - sorder.meli_total_amount + (sorder.meli_discount_seller_amount or sorder.meli_coupon_amount) ) > 1.0

            received_amount = sorder.meli_amount_to_invoice( meli=meli, config=config )
            conflict = ( received_amount == 0.0 )

            if conflict:
                #_logger.error("Order totals conflict, manual check needed.")
                continue;
            #if (1==2):
            #    received_amount = sorder.meli_total_amount

            #_logger.info("delivery_price:"+str(delivery_price)+" received_amount: "+str(received_amount) +" amount_total:"+str(sorder.amount_total) )
            # ENVÍO CON CUPÓN: la línea de envío debe llevar la venta a lo FACTURABLE
            # (received_amount), absorbiendo el cupón. Antes se usaba el envío BRUTO
            # (payments_shipment_amount) y, con cupón parcial, la reconciliación terminaba
            # dejando la línea en 0 (la venta no podía superar lo facturable). Ahora el
            # envío = received_amount - total de producto (= envío neto del cupón). Si el
            # cupón cubre TODO el envío (residual <= 0) -> 0, que es lo correcto (bonificado).
            # Solo se toca cuando hay cupón; sin cupón el residual == envío bruto (sin cambio).
            # FIX un caso (opción B): si el comprador paga el flete ENTERO
            # (shipping_seller_cost==0 y hay shipping_cost/receiver/payments_shipment_amount),
            # NO imputar el cupón al envío — la línea de envío debe quedar con el flete REAL
            # (del_price ya calculado arriba). En ese caso el cupón se imputa al PRODUCTO en
            # orders.py (mismo criterio _buyer_pays_full_shipping). Si el VENDEDOR paga el
            # flete (shipping_seller_cost>0), se mantiene el comportamiento anterior.
            _buyer_pays_full_shipping = (not shipment.shipping_seller_cost) and (
                order.payments_shipment_amount
                or shipment.shipping_receiver_cost
                or shipment.shipping_cost
            )
            _coupon = abs(sorder.meli_coupon_amount or 0.0)
            # El cupón solo se ABSORBE en la línea de ENVÍO en modo 'product_discount' (flag ON
            # histórico). En 'full' (made-whole, factura a precio pleno — un caso) y en
            # 'separate_line' la línea de envío queda con el flete REAL.
            _coupon_mode_ship = meli_resolve_coupon_invoice_mode(config)
            if _coupon_mode_ship == 'product_discount' and _coupon > 0.0 and received_amount and received_amount > 0 and not _buyer_pays_full_shipping:
                _dline_total = sum(l.price_total for l in sorder.order_line if l.is_delivery)
                _product_total = sorder.amount_total - _dline_total
                _ship_residual = received_amount - _product_total
                if _ship_residual < 0.0:
                    _ship_residual = 0.0
                _dp = ml_product_price_conversion( self, product_related_obj=product_shipping_id, price=_ship_residual, config=config,
                                                taxes=meli_predict_line_taxes(product_shipping_id, sorder, ml_line=False) )
                if type(_dp) == tuple and len(_dp):
                    _dp = _dp[0]
                delivery_price = _dp
                del_price = _ship_residual
                # [un caso] Si el cupon se imputa a la linea de ENVIO (modo product_discount,
                # un caso) ese criterio manda: es una eleccion explicita del cliente y no
                # se pisa con el flete bruto informado por ML.
                _ml_forced_ship = 0.0

            shipment_amount_cond = abs(received_amount - sorder.amount_total)>1.0 and (delivery_price>0.0)

            #_logger.info("shipment_amount_cond:"+str(shipment_amount_cond))

            shipment_amount_cond_fix = (sorder.amount_total - received_amount)>1.0 and (delivery_price>0.0)
            #_logger.info("shipment_amount_cond_fix:"+str(shipment_amount_cond_fix))

            shipment_amount_cond_fix2 = (sorder.amount_total - received_amount)<-1.0 and (delivery_price>0.0)
            #_logger.info("shipment_amount_cond_fix2:"+str(shipment_amount_cond_fix))

            #_logger.info("ship_carrier_id:"+str(ship_carrier_id)+" sorder.carrier_id:"+str(sorder.carrier_id))

            if shipment_amount_cond_fix and _ml_forced_ship:
                # [caso de un cliente] Esta valvula baja el flete a 0 cuando el total de la venta
                # supera lo cobrable segun el calculo interno (meli_amount_to_invoice). En el
                # caso del ticket se disparaba por un discount_seller_amount espurio
                # (62.205,93 con coupon_amount 0, que no entra en el cap de orders.py) y
                # pisaba un flete que ML SI informo y el comprador SI pago. Con el flag
                # encendido y el hueco de la venta ya validado, la valvula no corre.
                _logger.info(
                    "MELI %s: no se baja el flete a 0 — ML informa %.2f cobrado al "
                    "comprador y el hueco de la venta coincide (cobrable interno %.2f, "
                    "total %.2f).", sorder.name, _ml_forced_ship, received_amount,
                    sorder.amount_total or 0.0)
            elif shipment_amount_cond_fix:
                # un caso (un cliente): esta valvula ponia la linea de envio en 0 cuando el total
                # de la venta superaba lo cobrable (meli_amount_to_invoice). En las ordenes
                # donde ML no incluye el envio en paid_amount eso borraba un flete que el
                # comprador SI pago (medido 15-16 sep: 138 de 343 en $0). El flete ya NO se
                # infiere comparando contra lo pagado: la linea lleva lo que el envio de ML
                # dice que paga el comprador (0 si el vendedor lo subsidia). Si igual no
                # cierra, la diferencia la marca el control de confirmacion/factura.
                _logger.info(
                    "MELI %s: total %.2f > cobrable %.2f; la linea de envio queda en el "
                    "flete del comprador %.2f (no se baja a 0).", sorder.name,
                    sorder.amount_total or 0.0, received_amount or 0.0, delivery_price or 0.0)

            if shipment_amount_cond_fix2 and ship_carrier_id and sorder.carrier_id:
                #_logger.info("set_delivery_line (fix2):"+str(delivery_price))
                if (not including_shipping_cost=="never"):
                    set_delivery_line( sorder, delivery_price, "Defined by MELI" )


            if ship_carrier_id and (not sorder.carrier_id or sorder.carrier_id != ship_carrier_id):
                #_logger.info("set_delivery_line (set/update carrier):"+str(delivery_price))
                sorder.carrier_id = ship_carrier_id
                delivery_message = "Defined by MELI"
                if (not including_shipping_cost=="never"):
                    set_delivery_line(sorder, delivery_price, delivery_message )

            if (sorder.carrier_id):
                #activar para cuando no se quiere incluir en la factura? mejor setear para no ser facturado.. cuando es 0
                if ((1==2 and delivery_price<=0.0) or including_shipping_cost=="never"):
                    # [caso de un cliente] borrar la linea es la reescritura mas destructiva de
                    # todas y era la unica sin guard: sobre una venta ya facturada dejaba
                    # el pedido sin flete por debajo de su propia factura.
                    if not _meli_guard_delivery_write(sorder, get_delivery_line(sorder), 0.0):
                        sorder._remove_delivery_line()

                #UPDATE PRICE
                delivery_line = get_delivery_line(sorder)

                # [caso de un cliente] Esta regla y la de arriba (shipment_amount_cond_fix:
                # "si la venta supera lo cobrado, envio en 0") se deshacian mutuamente cuando el
                # producto SOLO ya iguala o supera lo cobrado (Full: el envio lo paga el
                # vendedor). Cada ciclo una ponia el envio en 0 y la siguiente lo reponia, y cada
                # vez el core borraba y recreaba la linea: en una venta confirmada eso postea
                # "Linea adicional con ..." (SO <n>: 1 por ciclo, 320 mensajes). Se repone el
                # precio solo si producto + envio no supera lo cobrado (mismo umbral que la regla
                # de arriba), asi ninguna de las dos deja un estado que la otra deshaga.
                _upd_ok = True
                if delivery_line and received_amount and delivery_price > 0.0:
                    _dl_total = sum(l.price_total for l in sorder.order_line if l.is_delivery)
                    _would_total = (sorder.amount_total - _dl_total) + float(del_price or 0.0)
                    _upd_ok = (_would_total - received_amount) <= 1.0

                if delivery_line and _upd_ok and abs(delivery_line.price_unit-delivery_price)>1.0:
                    delivery_message = "Defined by MELI"
                    #_logger.info("Agregar delivery line delivery_price:"+str(delivery_price))
                    set_delivery_line(sorder, delivery_price, delivery_message )


                # Set purchase_price (Coste) on the delivery line for margin calculation.
                # Priority: shipping_seller_cost (what ML charges the seller) > shipping_list_cost (fallback)
                # Also check sorder.meli_shipping_seller_cost as it may have been set from payment processing
                # before the shipment object got the value (timing issue).
                # [#caso-K64 cliente K, 26.350] el flete puede NO imputarse como coste (ver versions.py).
                # Con el flag apagado la linea de envio queda igual (se crea y se factura), pero
                # sin coste, y el margen del pedido no descuenta el flete.
                impute_ship_cost = meli_shipping_cost_as_purchase_price(config)
                ship_cost_for_purchase_price = (
                    shipment.shipping_seller_cost
                    or (sorder and sorder.meli_shipping_seller_cost)
                    or shipment.shipping_list_cost
                    or 0.0
                ) if impute_ship_cost else 0.0
                if not impute_ship_cost:
                    # Limpiar el coste que pudo haber quedado de antes de apagar el flag.
                    delivery_line = get_delivery_line( sorder )
                    if delivery_line and 'purchase_price' in delivery_line._fields and delivery_line.purchase_price:
                        delivery_line.purchase_price = 0.0
                elif ship_cost_for_purchase_price:
                    delivery_line = get_delivery_line( sorder )
                    if delivery_line and 'purchase_price' in delivery_line._fields:
                        new_purchase_price = sorder._ml_get_purchase_price_from_amount(
                            product=product_shipping_id,
                            amount=ship_cost_for_purchase_price,
                            amount_type="tax_included",
                            quantity=1.0 )
                        # Only write if value actually changed (avoid unnecessary triggers)
                        if delivery_line.purchase_price != new_purchase_price:
                            delivery_line.purchase_price = new_purchase_price

                if 1==1 and delivery_price<=0.0:
                    #_logger.info("Procesar delivery_price == 0")
                    delivery_line = get_delivery_line(sorder)
                    if delivery_line:
                        #_logger.info("Procesar delivery_price == 0 setear qty_to_invoice en 0")
                        # Only write if value actually changed (avoid unnecessary triggers)
                        # [caso de un cliente] Estas dos escrituras van DIRECTO sobre la linea y
                        # esquivaban el guard de set_delivery_line: la venta quedaba igual
                        # por debajo de su factura y encima el chatter decia "cambio no
                        # aplicado", que era falso. El guard va ANTES de escribir.
                        if not _meli_guard_delivery_write(sorder, delivery_line, 0.0):
                            if delivery_line.price_unit != 0.0:
                                delivery_line.price_unit = 0.0
                            if delivery_line.qty_to_invoice != 0:
                                delivery_line.qty_to_invoice = 0
                    #_logger.info("Procesar delivery_price == 0 remover linea")
                    #sorder._remove_delivery_line()
                elif delivery_price > 0.0:
                    # When delivery has a real cost (e.g. ENVIO-ME1), ensure qty_to_invoice=1
                    # so the line appears on the invoice. Carrier products typically use
                    # invoice_policy='delivery' which computes qty_to_invoice=0 until the
                    # picking is done — but for MeLi we invoice on payment, not on delivery.
                    delivery_line = get_delivery_line(sorder)
                    # [un caso] Este restore de qty_to_invoice escribe DIRECTO sobre la linea y
                    # quedo sin guard en el un caso (que solo cubrio la rama de precio 0). Con el
                    # flag del un caso esta rama pasa a alcanzar ventas que antes caian en la rama
                    # de 0, algunas YA FACTURADAS: reabrirles el flete a facturar seria emitir
                    # por fuera de lo que el cliente ya regularizo. El guard solo bloquea cuando
                    # el precio cambia de verdad, asi que el restore normal sigue igual.
                    if delivery_line and _meli_guard_delivery_write(sorder, delivery_line, delivery_price):
                        delivery_line = None
                    if delivery_line and delivery_line.state not in ('cancel',):
                        # [caso-K02, 26.307] ya no se escribe qty_to_invoice a mano: si el guard de venta
                        # facturada freno el precio, la linea seguia en $0 y quedaba "A facturar".
                        try:
                            delivery_line._meli_refresh_shipping_invoice_qty()
                        except Exception as _e:
                            _logger.warning(
                                "MELI shipment: could not refresh qty_to_invoice for SO %s: %s",
                                sorder.name, _e,
                            )
                #_logger.info("Finished _update_sale_order_shipping_info")
            return

    def _get_or_create_delivery_address(self, parent_partner, shipping_vals, create_if_not_found=False):
        Partner = self.env['res.partner']

        # 1) Try to find a similar existing delivery address
        existing = Partner.find_similar_delivery_address(
            parent_partner=parent_partner,
            address_vals=shipping_vals,
            similarity_threshold=0.82,  # tune per backend if needed
        )
        if existing:
            return existing
    
        if create_if_not_found:
            # 2) If none found, create a new child delivery contact
            shipping_vals = dict(shipping_vals)  # copy
            shipping_vals.update({
                'parent_id': parent_partner.id,
                'commercial_partner_id': parent_partner.id,
                'type': 'delivery',
            })
            return Partner.create(shipping_vals)

        return Partner

    def _meli_pack_invoice_partner( self, rp, pack_ref, pack_orders, partner_id, company, meli=None ):
        """[#caso-K17] Contacto de facturacion para la venta de un pack.

        Sale SIEMPRE de las ordenes del pack; nunca de mercadolibre.buyers, que guarda los datos de la
        ultima compra sincronizada del comprador:
        1) el contacto con el documento que ML informo, este en la orden que este;
        2) el contacto creado para ese pack (meli_order_id == pack_id);
        3) el documento de las ordenes que no lo tienen guardado (version anterior), pedido a ML;
        4) si ML no informo ninguno, el contacto con que se importo la orden.
        No depende de que orden se este procesando. Vacio = todavia no se sabe: la venta se crea cuando se
        importe la orden.
        """
        pack_orders = pack_orders.sorted(lambda o: (len(o.order_id or ''), o.order_id or '', o.id))
        contact = pack_orders._meli_billing_contact( main=partner_id, company=company )
        if contact:
            return contact.with_env(rp.env)
        companies = [('company_id','=',company.id)] if company else []
        contact = rp.search([('meli_order_id','=',pack_ref)]+companies, limit=1)
        contact = contact or rp.search([('meli_order_id','=',pack_ref), ('company_id','=',False)], limit=1)
        if contact or not partner_id:
            return contact or partner_id
        doc_number = next((o.billing_doc_number for o in pack_orders if o.billing_doc_number), '')
        for ordi in pack_orders.filtered(lambda o: not o.billing_partner_id) if meli and not doc_number else []:
            doc_number = ordi._meli_fetch_billing_doc( meli )
            if doc_number:
                break
        main_doc = partner_id._meli_document()
        if doc_number:
            contact = pack_orders._meli_billing_contact( main=partner_id, company=company, doc_number=doc_number )
            return contact.with_env(rp.env) or (not main_doc and partner_id) or contact
        contact = pack_orders.billing_partner_id[:1].with_env(rp.env)
        return contact or (not main_doc and partner_id) or contact

    def _meli_delivery_vals_to_write(self, deliv_id, vals):
        """[#caso-K58] Valores del contacto de ENTREGA que hay que escribir.

        - Un valor vacio (None/False/'') no pisa uno guardado: el receiver_address puede llegar
          incompleto (p. ej. armado desde el envio ya guardado) y eso no es un borrado de ML.
        - Solo se escribe lo que DIFIERE de lo guardado (_meli_partner_vals_changed): un write con un
          cambio real genera un mensaje de seguimiento en el contacto (contact_address_inline).
        """
        from .orders import _meli_partner_vals_changed
        out = {}
        for key, value in (vals or {}).items():
            if key not in deliv_id._fields:
                continue
            if value in (None, False, '') and deliv_id[key]:
                continue
            out[key] = value
        return _meli_partner_vals_changed(deliv_id, out)

    def partner_delivery_id( self, partner_id=None, Receiver=None, config=None ):
        #_logger.info("Processing partner_delivery_id for partner:"+str(partner_id and partner_id.name)+" Receiver:"+str(Receiver)+" config:"+str(config) )
        if (not Receiver or not partner_id):
            _logger.info("partner_delivery_id > no Partner or no Receiver")
            return None

        if (config and not config.mercadolibre_cron_get_orders_shipment_client):
            #_logger.info("Processing partner_delivery_id no config.mercadolibre_cron_get_orders_shipment_client")
            return None

        orders_obj = self.env['mercadolibre.orders']

        partner_shipping_id = None

        deliv_id = self.env["res.partner"].search([("parent_id","=",partner_id.id),
                                                ("type","=","delivery"),
                                                #('street','=',partner_id.street)
                                                ],
                                            limit=1)

        #_logger.info("partner_delivery_id > Receiver: "+str(Receiver) )

        # Ensure delivery partner always has a valid name (constraint: res_partner_check_name)
        receiver_name = Receiver.get("receiver_name") or ""
        if not receiver_name:
            receiver_name = partner_id.name or "Entrega MeLi"

        pdelivery_fields = {
            "type": "delivery",
            "parent_id": partner_id.id,
            'name': receiver_name,
            'street': Receiver['address_line'],
            #'street2': meli_buyer_fields['name'],
            'city': orders_obj.city(Receiver),
            'country_id': orders_obj.country(Receiver),
            'state_id': orders_obj.state(orders_obj.country(Receiver),Receiver),
            'zip': ("zip_code" in Receiver and Receiver["zip_code"]) or None
            #'zip': meli_buyer_fields['name'],
            #'phone': orders_obj.full_phone( Receiver ),
            #'email':contactfields['billingInfo_email'],
        }

        full_phone = orders_obj.full_phone( Receiver )
        if full_phone and not ("XXXX" in full_phone):
            # [#caso-K17] el telefono va a phone Y a mobile (WhatsApp/SMS leen mobile)
            pdelivery_fields.update(orders_obj._meli_phone_mobile_vals( full_phone ))
        if partner_id and partner_id.lang:
            pdelivery_fields["lang"] =  partner_id.lang

        pdelivery_fields.update(orders_obj.fix_locals(Receiver))
        
        #TODO: agregar un campo para diferencia cada delivery res partner al shipment y orden asociado, crear un binding usando values diferentes... y listo
        deliv_id = self.env["res.partner"].search([("parent_id","=",pdelivery_fields['parent_id']),
                                                    ("type","=","delivery"),
                                                    ('street','=',pdelivery_fields['street'])],
                                                    limit=1)
        
        deliv_id = deliv_id or self._get_or_create_delivery_address( parent_partner=partner_id, shipping_vals=pdelivery_fields  )

        if not deliv_id or len(deliv_id)==0:
            #_logger.info("Create partner delivery")
            respartner_obj = self.env['res.partner']
            try:
                deliv_id = respartner_obj.create(pdelivery_fields)
                if deliv_id:
                    #_logger.info("Created Res Partner Delivery "+str(deliv_id))
                    deliv_id._meli_address_mark_synced()  # [#caso-K03]
                    partner_shipping_id = deliv_id
            except Exception as e:
                _logger.error("Created res.partner delivery issue.")
                _logger.info(e, exc_info=True)
                pass;
        else:
            # Safety: never overwrite the buyer/parent partner with shipping data
            if deliv_id.id == partner_id.id:
                _logger.warning("partner_delivery_id: deliv_id matched buyer partner %s, skipping write to avoid name overwrite", partner_id.name)
                return None
            try:
                hchanges = False
                del pdelivery_fields["parent_id"]
                del pdelivery_fields["country_id"]
                del pdelivery_fields["state_id"]
                del pdelivery_fields["type"]
                # [#caso-K17] no pisar un mobile cargado a mano (distinto del phone)
                if "mobile" in pdelivery_fields and "mobile" not in orders_obj._meli_phone_mobile_vals( pdelivery_fields.get("phone"), deliv_id ):
                    del pdelivery_fields["mobile"]
                # [#caso-K58] solo lo que CAMBIA, y un dato ausente/vacio no borra lo guardado (ver
                # _meli_delivery_vals_to_write): sin esto el contacto alternaba el CP en cada import.
                pdelivery_fields = self._meli_delivery_vals_to_write(deliv_id, pdelivery_fields)
                hchanges = bool(pdelivery_fields)
                if hchanges and deliv_id._meli_address_manually_edited():
                    # [#caso-K03 cliente A] direccion editada a mano: se usa el contacto pero no se pisa
                    _logger.info("MELI #caso-K03 partner_delivery_id: contacto id=%s editado a mano, no se actualiza", deliv_id.id)
                elif hchanges:
                    deliv_id.write(pdelivery_fields)
                    deliv_id._meli_address_mark_synced()
                elif not deliv_id.meli_address_sync_hash:
                    deliv_id._meli_address_mark_synced()
                partner_shipping_id = deliv_id
            except:
                _logger.error("Updating res.partner delivery issue.")
                pass;
        #_logger.info("Processing partner_delivery_id partner_shipping_id:"+str(partner_shipping_id and partner_shipping_id.name) )
        return partner_shipping_id

    #Return shipment object based on mercadolibre.orders "order"
    def fetch_shipment( self, order, meli=None, config=None ):
        #_logger.info("ship fetch")
        company = (config and "company_id" in config._fields and config.company_id) or config or self.env.user.company_id
        if not config:
            config = company
        company_only_domain = [('company_id','=',company.id)]
        company_none_domain = [('company_id','=',False)]  

        sale_order_pack = None
        saleorder_obj = self.env['sale.order']
        saleorderline_obj = self.env['sale.order.line']
        product_obj = self.env['product.product']
        pricelist_obj = self.env['product.pricelist']
        respartner_obj = self.env['res.partner']

        orders_obj = self.env['mercadolibre.orders']
        shipment_obj = self.env['mercadolibre.shipment']
        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.need_login():
                return meli.redirect_login()

        ship_id = False
        shipment = None
        #_logger.info("order: "+str(order))
        if (order and "shipping_id" in order._fields and order.shipping_id):
            ship_id = order.shipping_id
        else:
            _logger.info("No hay orden o shipping_id")
            return None

        # #caso-K13: el envio y la venta del CARRITO se crean una sola vez aunque dos procesos lo importen
        # a la vez (re-entrante con el lock que ya tomo orders_update_order_json). Ver import_lock.py.
        _ml_pack = ("pack_id" in order._fields and order.pack_id) or None
        _busy = _meli_import_guard(self.env, [_ml_pack, order.order_id], [
            ('mercadolibre_shipment', 'shipping_id', [ship_id]),
            ('mercadolibre_orders', 'pack_id', [_ml_pack]),
        ], label='envio %s de la orden %s' % (ship_id, order.order_id))
        if _busy:
            return None

        ship_json = None
        if meli.access_token=="PASIVA":
            ship_json = {
                "id": ship_id,
                "logistic_type": order.shipment_logistic_type,
                "order_cost": 0,
                "base_cost": 0,
                "date_created": "",
                "last_updated": "",
                "site_id": "MLM",
                "order_id": order.order_id,
                "mode": "custom",
                "shipping_option": {
                    "name": "custom",
                    "cost": order.shipping_cost,
                    "list_cost": order.shipping_list_cost,
                },
                "receiver_address": {
                    "id": "ID_RECEPTORGLOBAL",
                    "receiver_phone": "XXXX",
                    "receiver_name": "RECEPTORGLOBAL",
                    "address_line": "ADDRESSLINE",
                    "comment": "",
                    "street_name": "STREETNAME",
                    "street_number": "11111",
                    "city": { "id": "MEX", "name": "México" },
                    "state": { "id": "DF", "name": "México" },
                    "country": { "id": "MX", "name": "México" },
                    "latitude": "00",
                    "longitude": "00",
                },
                "status": "undefined",
                "substatus": "undefined",
                "tracking_number": "XXXX",
                "tracking_method": "MMMM",
                "comments": "",
                "date_first_printed": "",
                "receiver_id": "GLOBALCOMPRADOR",
                "sender_id": "ZZZ",
            }
            response = True
        else:
            response = meli.get("/shipments/"+ str(ship_id),  {'access_token':meli.access_token})
        if (response):
            ship_json = ship_json or response.json()
            #_logger.info( ship_json )

            if "error" in ship_json:
                _logger.error( ship_json["error"] )
                _logger.error( ship_json["message"] )
            else:
                #_logger.info("Saving shipment fields")
                rcosts = None
                if meli.access_token=="PASIVA":
                    rcosts = {
                        "algo": True
                    }
                    rescosts = True
                else:
                    rescosts = meli.get("/shipments/"+ str(ship_id)+str('/costs'),  {'access_token':meli.access_token})
                if rescosts:
                    rcosts = rcosts or rescosts.json()
                    ship_json['costs'] = rcosts
                    recdiscounts = 'receiver' in rcosts and 'discounts' in rcosts['receiver'] and rcosts['receiver']['discounts']
                    if recdiscounts:
                        for discount in recdiscounts:
                            if 'promoted_amount' in discount:
                                ship_json['promoted_amount'] =  discount['promoted_amount'] or 0.0
                    # Costo del envío a cargo del COMPRADOR (receiver.cost). En órdenes
                    # pack/ME2 el flete no viene en payment.shipping_amount ni en
                    # shipping_option.cost — sí acá, en /costs → receiver.cost.
                    # Descontando lo que cubre el vendedor (receiver.cost_details): con envío
                    # gratis subsidiado, receiver.cost viene lleno y el comprador pagó 0.
                    # [#caso-K02/#caso-K21/#caso-K22] ...pero cost_details NO dice quien cobro: lo dice el pago MP
                    # marketplace_shipment del envio (ver receiver_cost.py y _meli_pack_receiver_cost).
                    _ship_seller = ship_json.get('sender_id') or (config.mercadolibre_seller_id
                                    if config and 'mercadolibre_seller_id' in config._fields else None)
                    ship_json['receiver_cost'] = self._meli_pack_receiver_cost(meli, ship_id, rcosts,
                                                                               seller_id=_ship_seller)
                    # [26.483] lo que ML le cobra al VENDEDOR, del mismo /costs (sin red extra).
                    ship_json['senders_cost'] = sender_seller_cost(rcosts, seller_id=_ship_seller)

                seller_id = None
                if config.mercadolibre_seller_user:
                    seller_id = config.mercadolibre_seller_user.id
                ship_fields = {
                    "name": "MSO ["+str(ship_id)+"] "+str("")+str(ship_json["status"])+"/"+str(ship_json["substatus"])+str(""),
                    'company_id': company.id,
                    'seller_id': seller_id,
                    "order": order.id,
                    "shipping_id": ship_json["id"],
                    "site_id": ship_json["site_id"],
                    "order_id": ship_json["order_id"],
                    "mode": ship_json["mode"],
                    "shipping_mode": ship_json["shipping_option"]["name"],
                    "date_created": ml_datetime(ship_json["date_created"]),
                    "last_updated": ml_datetime(ship_json["last_updated"]),
                    "order_cost": ship_json["order_cost"],
                    "shipping_cost": ("cost" in ship_json["shipping_option"] and ship_json["shipping_option"]["cost"]) or 0.0,
                    "shipping_list_cost": ("list_cost" in ship_json["shipping_option"] and ship_json["shipping_option"]["list_cost"]) or 0.0,
                    "shipping_receiver_cost": ('receiver_cost' in ship_json and ship_json['receiver_cost']) or 0.0,
                    "base_cost": ship_json["base_cost"],
                    'promoted_amount': ('promoted_amount' in ship_json and ship_json['promoted_amount']) or 0.0,
                    "status": ship_json["status"],
                    "substatus": ship_json["substatus"],
                    #"status_history": ship_json["status_history"],
                    "tracking_number": ship_json["tracking_number"],
                    "tracking_method": ship_json["tracking_method"],
                    "comments": ship_json["comments"] or '',
                    "date_first_printed": ml_datetime(ship_json["date_first_printed"]),
                    "receiver_id": ship_json["receiver_id"],
                    "sender_id": ship_json["sender_id"],
                    "logistic_type": ("logistic_type" in ship_json and ship_json["logistic_type"]) or ""
                }

                # Parse status_history
                if "status_history" in ship_json and ship_json["status_history"]:
                    import json
                    sh = ship_json["status_history"]
                    try:
                        ship_fields["status_history_json"] = json.dumps(sh)
                    except Exception:
                        pass
                    for sh_key, sh_field in [
                        ("date_handling", "date_handling"),
                        ("date_ready_to_ship", "date_ready_to_ship"),
                        ("date_shipped", "date_shipped"),
                        ("date_delivered", "date_delivered"),
                        ("date_first_visit", "date_first_visit"),
                        ("date_not_delivered", "date_not_delivered"),
                        ("date_returned", "date_returned"),
                        ("date_cancelled", "date_cancelled"),
                    ]:
                        if sh.get(sh_key):
                            ship_fields[sh_field] = ml_datetime(sh[sh_key])

                # Parse shipping_option estimated delivery (fallback when no lead_time)
                shipping_option = ship_json.get("shipping_option") or {}
                if shipping_option:
                    so_edt = shipping_option.get("estimated_delivery_time") or {}
                    if so_edt and so_edt.get("date") and not ship_fields.get("estimated_delivery_date"):
                        ship_fields["estimated_delivery_date"] = ml_datetime(so_edt["date"])
                    if so_edt and so_edt.get("pay_before"):
                        ship_fields["estimated_pay_before"] = ml_datetime(so_edt["pay_before"])
                    so_edl = shipping_option.get("estimated_delivery_limit") or {}
                    if so_edl and so_edl.get("date") and not ship_fields.get("estimated_delivery_limit"):
                        ship_fields["estimated_delivery_limit"] = ml_datetime(so_edl["date"])
                    so_edf = shipping_option.get("estimated_delivery_final") or {}
                    if so_edf and so_edf.get("date") and not ship_fields.get("estimated_delivery_final"):
                        ship_fields["estimated_delivery_final"] = ml_datetime(so_edf["date"])
                    so_buf = shipping_option.get("buffering") or {}
                    if so_buf.get("date"):
                        ship_fields["estimated_buffering_date"] = ml_date(so_buf["date"])
                    so_esl = shipping_option.get("estimated_schedule_limit") or {}
                    if so_esl.get("date"):
                        ship_fields["estimated_schedule_limit"] = ml_datetime(so_esl["date"])
                    so_pprom = shipping_option.get("pickup_promise") or {}
                    if so_pprom.get("from"):
                        ship_fields["pickup_promise_from"] = ml_datetime(so_pprom["from"])
                    if so_pprom.get("to"):
                        ship_fields["pickup_promise_to"] = ml_datetime(so_pprom["to"])
                    so_dpd = shipping_option.get("desired_promised_delivery") or {}
                    if so_dpd.get("from"):
                        ship_fields["desired_promised_delivery"] = ml_datetime(so_dpd["from"])

                # Parse lead_time data (delivery estimates, shipping method, etc.)
                lead_time = ship_json.get("lead_time") or {}
                if lead_time:
                    sm = lead_time.get("shipping_method") or {}
                    ship_fields.update({
                        "shipping_method_id": sm.get("id", ""),
                        "shipping_method_type": sm.get("type", ""),
                        "shipping_method_name": sm.get("name", ""),
                        "shipping_method_deliver_to": sm.get("deliver_to", ""),
                        "service_id": lead_time.get("service_id", ""),
                        "cost_type": lead_time.get("cost_type", ""),
                    })

                    edt = lead_time.get("estimated_delivery_time") or {}
                    if edt:
                        ship_fields.update({
                            "estimated_delivery_type": edt.get("type", ""),
                            "estimated_delivery_date": ml_datetime(edt.get("date")),
                            "estimated_delivery_shipping": edt.get("shipping", 0),
                            "estimated_delivery_handling": edt.get("handling", 0),
                            "estimated_delivery_unit": edt.get("unit", ""),
                        })
                        offset = edt.get("offset") or {}
                        if offset.get("date"):
                            ship_fields["estimated_delivery_offset_date"] = ml_datetime(offset["date"])

                    ehl = lead_time.get("estimated_handling_limit") or {}
                    if ehl.get("date"):
                        ship_fields["estimated_handling_limit"] = ml_datetime(ehl["date"])

                    ede = lead_time.get("estimated_delivery_extended") or {}
                    if ede.get("date"):
                        ship_fields["estimated_delivery_extended"] = ml_datetime(ede["date"])

                    edl = lead_time.get("estimated_delivery_limit") or {}
                    if edl.get("date"):
                        ship_fields["estimated_delivery_limit"] = ml_datetime(edl["date"])

                    edf = lead_time.get("estimated_delivery_final") or {}
                    if edf.get("date"):
                        ship_fields["estimated_delivery_final"] = ml_datetime(edf["date"])

                    delays = lead_time.get("delay") or []
                    if delays:
                        ship_fields["delay"] = ",".join(str(d) for d in delays)

                # Fecha límite de despacho (un caso, 5-oct-2026): ML dejó de mandar
                # estimated_handling_limit en /shipments/{id} (ni lead_time ni
                # shipping_option). La fecha que el vendedor ve en ML sale de
                # GET /shipments/{id}/sla -> expected_date. Sólo para envíos todavía
                # por despachar, con timeout corto, y cualquier falla deja el campo
                # como estaba: nunca rompe el fetch.
                # 26.661: un 403 de /sla (envio que el token no puede ver) se recuerda 24 h por
                # envio y no se vuelve a pedir en cada corrida (era ruido repetido en el log).
                _sla_key = (self.env.cr.dbname, str(ship_id))
                _sla_403_at = _MELI_SLA_403.get(_sla_key)
                if _sla_403_at and (_sla_mono() - _sla_403_at) < _MELI_SLA_403_TTL:
                    _sla_skip = True
                else:
                    _sla_skip = False
                    _MELI_SLA_403.pop(_sla_key, None)
                if (not _sla_skip and not ship_fields.get("estimated_handling_limit")
                        and meli.access_token != "PASIVA"
                        and ship_json.get("status") in ("pending", "handling", "ready_to_ship")):
                    try:
                        ressla = meli.get("/shipments/" + str(ship_id) + "/sla",
                                          {'access_token': meli.access_token, 'timeout': 5})
                        sla_json = ressla and ressla.json()
                        if isinstance(sla_json, dict) and str(sla_json.get("status")) == "403":
                            if len(_MELI_SLA_403) > 5000:
                                _MELI_SLA_403.clear()
                            _MELI_SLA_403[_sla_key] = _sla_mono()
                        sla_date = isinstance(sla_json, dict) and sla_json.get("expected_date")
                        sla_ehl = sla_date and ml_datetime(sla_date)
                        if sla_ehl:
                            ship_fields["estimated_handling_limit"] = sla_ehl
                        else:
                            _logger.info("Shipment %s: /sla sin expected_date: %s", ship_id, str(sla_json)[:200])
                    except Exception as e:
                        _logger.warning("Shipment %s: /sla error: %s", ship_id, e)

                if "receiver_address" in ship_json and ship_json["receiver_address"]:
                    ship_fields.update({
                        "receiver_address_id": ship_json["receiver_address"]["id"],
                        "receiver_address_phone": ship_json["receiver_address"]["receiver_phone"],
                        "receiver_address_name": ship_json["receiver_address"]["receiver_name"],
                        "receiver_address_line": ship_json["receiver_address"]["address_line"],
                        "receiver_address_comment": ship_json["receiver_address"]["comment"],
                        "receiver_street_name": ship_json["receiver_address"]["street_name"],
                        "receiver_street_number": ship_json["receiver_address"]["street_number"],
                        "receiver_city": ship_json["receiver_address"]["city"]["name"],
                        "receiver_city_code": ship_json["receiver_address"]["city"]["id"],
                        "receiver_state": ship_json["receiver_address"]["state"]["name"],
                        "receiver_state_code": ship_json["receiver_address"]["state"]["id"],
                        "receiver_country": ship_json["receiver_address"]["country"]["name"],
                        "receiver_country_code": ship_json["receiver_address"]["country"]["id"],
                        "receiver_latitude": ship_json["receiver_address"]["latitude"],
                        "receiver_longitude": ship_json["receiver_address"]["longitude"],
                        "receiver_zip_code": (("zip_code" in ship_json["receiver_address"]) and ship_json["receiver_address"]["zip_code"]) or False,
                        # Barrio / municipio del receiver (pueden venir como dict {id,name} o ausentes)
                        "receiver_neighborhood": ((ship_json["receiver_address"].get("neighborhood") or {}).get("name")) or False,
                        "receiver_municipality": ((ship_json["receiver_address"].get("municipality") or {}).get("name")) or False
                    })
                    receiver_phone = ("receiver_phone" in ship_json["receiver_address"] and ship_json["receiver_address"]["receiver_phone"] and not "XXXX" in ship_json["receiver_address"]["receiver_phone"] and ship_json["receiver_address"]["receiver_phone"])
                    if receiver_phone:
                        ship_fields.update({"receiver_address_phone": receiver_phone })

                if "sender_address" in ship_json and ship_json["sender_address"]:
                    ship_fields.update({
                        "sender_address_id": ship_json["sender_address"]["id"],
                        "sender_address_line": ship_json["sender_address"]["address_line"],
                        "sender_address_comment": ship_json["sender_address"]["comment"],
                        "sender_street_name": ship_json["sender_address"]["street_name"],
                        "sender_street_number": ship_json["sender_address"]["street_number"],
                        "sender_city": ship_json["sender_address"]["city"]["name"],
                        "sender_state": ship_json["sender_address"]["state"]["name"],
                        "sender_country": ship_json["sender_address"]["country"]["name"],
                        "sender_latitude": ship_json["sender_address"]["latitude"],
                        "sender_longitude": ship_json["sender_address"]["longitude"],
                    });

                items_json = []

                if meli.access_token=="PASIVA":
                    response2 = True
                    oitems = order
                    #buscar las ordenes asociadas al pack_id
                    if order.pack_id:
                        oitems = self.env["mercadolibre.orders"].search([("pack_id","=",order.pack_id)])

                    for oitem in oitems:
                        itemjson = {
                            "order_id": oitem.order_id,
                            "id": oitem.id,
                            "item_id": oitem.order_items and oitem.order_items[0].order_item_id,
                            "description": oitem.order_items and oitem.order_items[0].posting_id.name,
                            "variation_id": oitem.order_items and oitem.order_items[0].seller_sku,
                        }
                        items_json.append(itemjson)
                else:
                    response2 = meli.get("/shipments/"+ str(ship_id)+"/items",  {'access_token':meli.access_token})

                all_orders = []
                all_orders_ids = []

                if (response2):
                    items_json = items_json or response2.json()
                    if "error" in items_json:
                        _logger.error( items_json["error"] )
                        _logger.error( items_json["message"] )
                    else:
                        if (len(items_json)>1 or ( len(items_json)==1 and order.pack_order==True ) ):
                            #_logger.info("Es carrito")
                            ship_fields["pack_order"] = True
                        else:
                            ship_fields["pack_order"] = False

                        full_orders = False
                        
                        coma = ""
                        packed_order_ids =""
                        items_json_sorted = sorted(items_json, key=lambda x: x["order_id"], reverse=False)
                        #_logger.info("items_json_sorted:"+str(items_json_sorted))
                        for item in items_json_sorted:
                            #check mercadolibre_orders for full pack
                            if "order_id" in item:
                                #search order, if not present search orders...
                                #search by meli_order_id in mercadolibre.orders
                                #_logger.info(item)
                                item_order = orders_obj.search( [("order_id",'=',item["order_id"])], limit=1 )
                                if len(item_order):
                                    all_orders.append(item_order)
                                    all_orders_ids.append(item_order.id)
                                    packed_order_ids+= coma + item["order_id"]
                                    coma = ","
                        full_orders = ( len(items_json) == len(all_orders) )
                        for ordi in all_orders:
                            if (ordi.order_id==ordi.name):
                                full_orders = False
                                break;

                        #_logger.info(items_json)
                        #_logger.info("full_orders:"+str(full_orders))
                        if (full_orders):
                            #We can create order with all items now
                            ship_fields["orders"] = [(6, 0, all_orders_ids)]

                #shipment = shipment_obj.search([('shipping_id','=', ship_id)],limit=1)
                query = """SELECT id
                FROM   mercadolibre_shipment
                WHERE
                shipping_id = %s
                """
                cr = MeliCr( self )
                respquery = cr.execute(query, (str(ship_id),))
                results = cr.fetchall()
                shipment_ids = results
                shipment = False
                #_logger.info("shipment_ids:"+str(shipment_ids)+" ship_id:"+str(ship_id))
                if (not shipment_ids):
                #if ( or len(shipment)==0):
                    #_logger.info("Importing shipment: " + str(ship_id))
                    #_logger.info(str(ship_fields))
                    shipment = shipment_obj.create((ship_fields))
                    if (shipment):
                        #_logger.info("Created shipment ok!")
                        pass;
                else:
                    #_logger.info("Updating shipment: " + str(ship_id))
                    shipment = shipment_obj.sudo().browse(shipment_ids and shipment_ids[0])
                    if (shipment):
                        shipment.write((ship_fields))

                if shipment and items_json:
                    #mercadolibre.shipment.item
                    #_logger.info("items_json: "+str(items_json))
                    for item in items_json:
                        shipment.update_item(item)

                    # Generar preview JPG de la etiqueta PDF (solo si pdf2image está disponible)
                    if PDF2IMAGE_AVAILABLE:
                        try:
                            if shipment.pdf_filename and not shipment.pdfimage_filename:
                                data = base64.b64decode(shipment.pdf_file)
                                images = convert_from_bytes(data, dpi=300, fmt='jpg')
                                for image in images:
                                    image_filename = "/tmp/%s-page%d.jpg" % ("Shipment_" + shipment.shipping_id, images.index(image))
                                    image.save(image_filename, "JPEG")
                                    if images.index(image) == 0:
                                        imgdata = urlopen("file://" + image_filename).read()
                                        shipment.pdfimage_file = base64encode(imgdata)
                                        shipment.pdfimage_filename = "Shipment_" + shipment.shipping_id + ".jpg"
                        except Exception as e:
                            _logger.debug("Error converting pdf to jpg: %s", str(e))
                            pass

                # el envio se actualiza; la venta bloqueada, no (se mira antes de escribir en ella)
                pack_orders = order
                for ordi in (all_orders or []):
                    pack_orders |= ordi
                _blocked = ((shipment and shipment.sale_order or self.env["sale.order"]) | pack_orders._meli_linked_sales()
                            ).filtered('meli_update_forbidden')[:1]
                if _blocked:
                    meli_log_update_forbidden(_logger, _blocked, " (envio)")
                    return {'error': 'Forbidden to update sale order by meli_oerp', 'meli_update_forbidden': True}

                #associate order if it was non pack order created bir orders.py
                if (ship_fields["pack_order"]==False):
                    sorder = self.env["sale.order"].search( [ ('meli_order_id','=',ship_fields["order_id"]) ], limit=1 )
                    if sorder:
                        shipment.sale_order = sorder[0]
                        sorder.meli_shipment = shipment
                        #_logger.info("setting meli_shipping_amount:"+str(sorder)+" all_orders: " +str(all_orders))
                        if all_orders:
                            sorder.meli_shipping_amount = all_orders and all_orders[0] and all_orders[0].payments_shipment_amount

                #if its a pack order, create it, oif full_orders were fetched (we can force this now)
                #_logger.info("full_orders:"+str(full_orders))
                #_logger.info("all_orders:"+str(all_orders))
                if (full_orders and ship_fields["pack_order"]):
                    plistid = None
                    if (config and config.mercadolibre_pricelist):
                        plistid = config.mercadolibre_pricelist
                    else:
                        error = { "error": "orders_update_order_json (shipment) > no pricelist defined. Check config pricelist config: " + str(config and config.name)+" pricelist: "+str(config and config.mercadolibre_pricelist) }
                        _logger.error(error)
                        #_logger.info( "orders_update_order_json > filter:" + str(error) )
                        return error


                    #buyer_ids = buyers_obj.search([  ('buyer_id','=',buyer_fields['buyer_id'] ) ] )
                    partner_invoice_meli_order_id = str(all_orders[0]['pack_id'] or all_orders[0]['id'])
                    # with_user(1): el cron corre como uid restringido por módulos de terceros
                    # (ej: exe_restriction_user_16) que filtran res.partner.search por user_id → no
                    # ve los partners de compradores MeLi (user_id NULL). SUPERUSER bypasea el override
                    # (mismo fix que en orders.py). El pack/FULL SO depende de encontrar este partner.
                    _rp_su = respartner_obj.with_user(1)
                    partner_id = _rp_su.search([  ('meli_buyer_id','=',ship_fields['receiver_id'] ) ]+company_only_domain, limit=1 )
                    if not partner_id:
                        partner_id = _rp_su.search([  ('meli_buyer_id','=',ship_fields['receiver_id'] ) ]+company_none_domain, limit=1 )

                    # [#caso-K17] contacto de facturacion del pack: sale de todas las órdenes del pack.
                    # Con la venta ya creada no se le pregunta a ML: rige el dato guardado o el receptor que tiene.
                    _linked_sales = pack_orders._meli_linked_sales()
                    if _linked_sales:
                        partner_invoice_id = (pack_orders._meli_billing_contact( main=partner_id, company=company )
                                              or _linked_sales._meli_sync_receiver()).with_env( _rp_su.env )
                    else:
                        partner_invoice_id = self._meli_pack_invoice_partner( _rp_su, partner_invoice_meli_order_id,
                            pack_orders, partner_id, company, meli=meli )

                    original_contact_partner_id = partner_id
                    partner_shipping_id = None
                    # [#caso-K03] si la entrega del pedido del pack se fijo a mano no se busca / actualiza el contacto
                    _meli_k03_pack_so = self.env["sale.order"].search([('meli_order_id', '=', packed_order_ids)], order="id asc", limit=1)
                    if "receiver_address" in ship_json and not (_meli_k03_pack_so and _meli_k03_pack_so._meli_address_locked('partner_shipping_id')):
                        if config.mercadolibre_cron_get_orders_shipment_client:
                            partner_shipping_id = self.partner_delivery_id( partner_id=original_contact_partner_id, Receiver=ship_json["receiver_address"], config=config )


                    mercadolibre_contact_partner_id = ("mercadolibre_contact_partner" in config._fields and config.mercadolibre_contact_partner)
                    if (mercadolibre_contact_partner_id and not mercadolibre_contact_partner_id.meli_update_forbidden):
                        # 26.665: escribir sólo si cambia (el write redundante choca con pedidos concurrentes: could not serialize access)
                        mercadolibre_contact_partner_id.meli_update_forbidden = True

                    mercadolibre_invoice_partner_id = ("mercadolibre_invoice_partner" in config._fields and config.mercadolibre_invoice_partner)
                    if (mercadolibre_invoice_partner_id and not mercadolibre_invoice_partner_id.meli_update_forbidden):
                        # 26.665: escribir sólo si cambia (el write redundante choca con pedidos concurrentes: could not serialize access)
                        mercadolibre_invoice_partner_id.meli_update_forbidden = True

                    mercadolibre_shipping_partner_id = ("mercadolibre_shipping_partner" in config._fields and config.mercadolibre_shipping_partner)
                    if (mercadolibre_shipping_partner_id and not mercadolibre_shipping_partner_id.meli_update_forbidden):
                        # 26.665: escribir sólo si cambia (el write redundante choca con pedidos concurrentes: could not serialize access)
                        mercadolibre_shipping_partner_id.meli_update_forbidden = True

                    partner_id =  mercadolibre_contact_partner_id or partner_id
                    # 26.444: MLM con RFC propio del comprador => su contacto fiscal, no el predeterminado
                    _mx_pack_so = self.env["sale.order"].search([('meli_order_id', '=', packed_order_ids)], order="id asc", limit=1)
                    partner_invoice_id, _mx_invoice_by_rfc = self.env['mercadolibre.orders']._meli_mx_invoice_partner(
                        mercadolibre_invoice_partner_id, partner_invoice_id, config=config, company=company,
                        site_id=None, sorder=_mx_pack_so)
                    partner_shipping_id = mercadolibre_shipping_partner_id or partner_shipping_id


                    # sin comprador importado (contacto fijo por configuracion) no hay dato que esperar
                    if original_contact_partner_id and not partner_invoice_id and not pack_orders._meli_linked_sales():
                        _logger.warning("MELI: pack %s sin datos fiscales de su orden: la venta se crea al importarla",
                                        partner_invoice_meli_order_id)
                        return shipment

                    if (partner_id.id):
                        oname = "pack_id" in all_orders[0] and all_orders[0]["pack_id"] and str(  "ML %s" % ( str(all_orders[0]["pack_id"]) ) )
                        oname = oname or str("ML %s" % ( str(all_orders[0]["order_id"]) ) )
                        #sorder_pack = self.env["sale.order"].search( [ '|',('meli_order_id','=',packed_order_ids), ('name','like', str(oname)) ], order="id asc", limit=1 )
                        sorder_pack = self.env["sale.order"].search( [ ('meli_order_id','=',packed_order_ids) ], order="id asc", limit=1 )
                        if (sorder_pack and sorder_pack.meli_update_forbidden):
                            meli_log_update_forbidden(_logger, sorder_pack, " (envio)")  # 26.309 (caso-K02): WARNING una vez
                            return {'error': 'Forbidden to update sale order by meli_oerp', 'meli_update_forbidden': True}

                        sorder = sorder_pack
                        totales = {}
                        totales['total_amount'] = 0
                        totales['paid_amount'] = 0
                        totales['coupon_amount'] = 0
                        totales['financing_fee_amount'] = 0
                        totales['shipping_amount'] = 0

                        mercadolibre_use_payment_shipping_amount = True
                        if (config and "mercadolibre_use_payment_shipping_amount" in config._fields):
                            mercadolibre_use_payment_shipping_amount = config.mercadolibre_use_payment_shipping_amount
                        
                        for oi in all_orders:
                            ord = oi
                            totales['total_amount']+= ord["total_amount"]
                            totales['paid_amount']+= ord["paid_amount"]
                            totales['coupon_amount']+= ord["coupon_amount"]
                            totales['financing_fee_amount']+= ord["financing_fee_amount"]
                            if mercadolibre_use_payment_shipping_amount:
                                totales['shipping_amount']+= ord.payments_shipment_amount
                            else:
                                totales['shipping_amount'] = shipment.shipping_cost

                        # 26.318 (#caso-K13 B): descuento del vendedor del PACK (suma de los miembros) y bruto
                        # para prorratearlo por ítem. Va también a la venta (meli_discount_seller_amount) para
                        # que el importe a facturar sepa que el descuento ya está en las líneas.
                        _pack_disc, _pack_gross = self.env['mercadolibre.orders']._meli_pack_seller_discount(all_orders)

                        #fix ML order_json... for pack_order "shipping_cost" added
                        if not mercadolibre_use_payment_shipping_amount and shipment.shipping_cost:
                            totales['paid_amount']+= shipment.shipping_cost

                        # Fallback pack/ME2: el flete del COMPRADOR (receiver.cost) no viene
                        # en los pagos ni en shipping_option.cost — sumarlo una vez al total
                        # del pack para que la factura cierre con lo que pagó el comprador.
                        if not totales['shipping_amount'] and shipment.shipping_receiver_cost:
                            totales['shipping_amount'] = shipment.shipping_receiver_cost
                            totales['paid_amount'] += shipment.shipping_receiver_cost

                        order_json = {
                            "id": all_orders[0]["order_id"],
                            'status': all_orders[0]["status"],
                            'status_detail': all_orders[0]["status_detail"] or '' ,
                            'total_amount': totales["total_amount"],
                            'paid_amount': totales["paid_amount"], #added shipment.shipping_cost,
                            'coupon': { "amount": totales["coupon_amount"] },
                            'financing_fee_amount': totales['financing_fee_amount'],
                            'currency_id': all_orders[0]["currency_id"],
                            "date_created": all_orders[0]["date_created"],
                            "date_closed": all_orders[0]["date_closed"],
                        }

                        meli_order_fields = self.env['mercadolibre.orders'].prepare_sale_order_vals( order_json=order_json, meli=meli, config=config, sale_order=sorder_pack, shipment=shipment )
                        #meli_order_fields.update({
                        #    'partner_id': partner_id.id,
                        #    'pricelist_id': plistid.id,
                        #})
                        meli_order_fields.update({
                            #TODO: "add parameter for pack_id":
                            #'name': "ML %i" % ( all_orders[0]["pack_id"] ),
                            #'name': "ML %s" % ( str(all_orders[0]["order_id"]) ),
                            'pricelist_id': plistid and plistid.id,
                            #'meli_order_id': '%i' % (order_json["id"]),
                            'meli_order_id': packed_order_ids,
                            'meli_orders': [(6, 0, all_orders_ids)],
                            'meli_shipping_id': shipment.shipping_id,
                            'meli_shipping': shipment,
                            'meli_shipment': shipment.id,
                            #'meli_status': all_orders[0]["status"],
                            #'meli_status_detail': all_orders[0]["status_detail"] or '' ,
                            #'meli_total_amount': shipment.order_cost,
                            'meli_shipping_amount': totales["shipping_amount"],
                            'meli_shipping_cost': shipment.shipping_cost,
                            'meli_shipping_list_cost': shipment.shipping_list_cost,
                            #'meli_paid_amount': shipment.order_cost,
                            'meli_fee_amount': 0.0,
                            #'meli_currency_id': all_orders[0]["currency_id"],
                            'meli_date_created': ml_datetime(all_orders[0]["date_created"]) or all_orders[0]["date_created"],
                            'meli_date_closed': ml_datetime(all_orders[0]["date_closed"]) or all_orders[0]["date_created"],
                        })
                        if 'meli_discount_seller_amount' in self.env['sale.order']._fields:
                            meli_order_fields['meli_discount_seller_amount'] = _pack_disc
                        #TODO: agregar un campo para diferencia cada delivery res partner al shipment y orden asociado, crear un binding usando values diferentes... y listo
                        #_logger.info("ship_json[receiver_address]:"+str(ship_json["receiver_address"]) )
                        if ('account.payment.term' in self.env):
                            inmediate_or_not = ('mercadolibre_payment_term' in config._fields and config.mercadolibre_payment_term) or ('mercadolibre_payment_term' in company._fields and company.mercadolibre_payment_term) or None
                            if inmediate_or_not:
                                meli_order_fields["payment_term_id"] = inmediate_or_not.id


                        # [26.671, un cliente] opción «Usar el contacto fiscal como cliente del pedido» (apagada por defecto)
                        partner_id, partner_shipping_id = self.env['mercadolibre.orders']._meli_order_customer(
                            config, partner_id, partner_invoice_id or None, partner_shipping_id, sorder=sorder_pack[:1],
                            contact_default=mercadolibre_contact_partner_id or None,
                            invoice_default=mercadolibre_invoice_partner_id or None)

                        if partner_id:
                            partner_already_set = (sorder and sorder.partner_id and sorder.partner_id.id == partner_id.id)
                            if not partner_already_set:
                                meli_order_fields.update({'partner_id': (partner_id and partner_id.id)})

                        # [#caso-K03 cliente A] factura / entrega: al crear o si estan vacias; despues solo si nadie las cambio a mano
                        sorder = sorder_pack
                        self.env["sale.order"].browse(sorder_pack[:1].ids)._meli_merge_ml_addresses(
                            meli_order_fields, invoice_partner=partner_invoice_id or None,
                            shipping_partner=partner_shipping_id or None)

                        # 26.444 uso de CFDI del pack: con el contacto fiscal del comprador, el uso que ML
                        # le informo (las ordenes del pack lo escribieron en el contacto); con RFC generico, S01.
                        _mx_orders = self.env['mercadolibre.orders']
                        _mx_inv_eff = (sorder_pack[:1].partner_invoice_id
                                       if 'partner_invoice_id' not in meli_order_fields and sorder_pack[:1]
                                       else partner_invoice_id)
                        meli_order_fields.update(_mx_orders._meli_mx_pack_usage_vals(
                            _mx_inv_eff, _mx_invoice_by_rfc, config=config, company=company, sorder=sorder_pack[:1]))

                        if ("pack_id" in all_orders[0] and all_orders[0]["pack_id"]):
                            meli_order_fields['name'] = "ML %s" % ( str(all_orders[0]["pack_id"]) )
                            #meli_order_fields['pack_id'] = all_orders[0]["pack_id"]

                        if (not sorder_pack and config.mercadolibre_seller_user):
                            meli_order_fields["user_id"] = config.mercadolibre_seller_user.id
                        if (not sorder_pack and config.mercadolibre_seller_team):
                            meli_order_fields["team_id"] = config.mercadolibre_seller_team.id

                        if (len(sorder_pack)):
                            sorder_pack = sorder_pack[0]
                            #_logger.info("Update sale.order pack")
                            #_logger.info(meli_order_fields)
                            is_locked = (sorder_pack and sorder_pack.state in ["done"]) or ("locked" in sorder_pack._fields and sorder_pack.locked)
                            if (sorder_pack.state in ['sale','done']) or is_locked:
                                del meli_order_fields["pricelist_id"]
                            elif meli_order_fields.get("pricelist_id") == sorder_pack.pricelist_id.id:
                                # [#caso-K21 cliente F] misma lista: no reescribir (recompute de lineas, ver orders.py)
                                del meli_order_fields["pricelist_id"]

                            #sorder_pack.meli_fix_team( meli=meli, config=config )
                            if (sorder_pack.state in ['draft']):
                                _logger.info("Pack Sale Order writing")
                                sorder_pack.write(meli_order_fields)
                            #sorder_pack.meli_fix_team( meli=meli, config=config )
                        else:
                            # Sanitize vals for compatibility with auditlog (copy.deepcopy)
                            safe_fields = {}
                            for k, v in meli_order_fields.items():
                                if hasattr(v, '_ids'):
                                    safe_fields[k] = v.id if len(v) == 1 else v.ids
                                else:
                                    safe_fields[k] = v
                            sorder_pack = self.env["sale.order"].create(safe_fields)
                            #_logger.info("Create sale.order pack: ALL PASS OK")
                            if sorder_pack:
                                sorder_pack.meli_fix_team( meli=meli, config=config )
                                meli_message_post(order, "Venta de Odoo creada (carrito)", config=config, routine=True)
                    
                        if (sorder_pack.id):
                            shipment.sale_order = sorder_pack
                            sorder_pack.meli_shipment = shipment
                            sorder_pack._meli_check_billing_conflict( config=config )

                            order.sale_order = sorder_pack
                            order.shipping_cost = shipment.shipping_cost
                            #order.shipping_seller_cost = shipment.shipping_seller_cost
                            
                            order.shipping_list_cost = shipment.shipping_list_cost

                            #creating and updating all items related to ml.orders
                            sorder_pack.meli_fee_amount = 0.0

                            for mOrder in all_orders:
                                #Each Order one product with one price and one quantity
                                mOrder.sale_order = sorder_pack
                                product_related_obj = mOrder.order_items and (mOrder.order_items[0].product_id or mOrder.order_items[0].posting_id.product_id)
                                if not (product_related_obj):
                                    #error = { 'error': 'No product related to meli_id '+str(Item['item']['id']), 'item': str(Item['item']) }
                                    _logger.error("Error adding order line: product not found in database: " + str(mOrder.order_items and mOrder.order_items[0]["order_item_title"]) )
                                    #mOrder and mOrder.message_post(body=str(error["error"])+"\n"+str(error["item"]),message_type=order_message_type)
                                    continue;
                                unit_price = mOrder.order_items and mOrder.order_items[0]["unit_price"]

                                tax_field = SaleOrderLineTaxField( self )
                                uom_field = SaleOrderLineUomField( self )
                                saleorderline_item_fields = {
                                    'company_id': company.id,
                                    'order_id': shipment.sale_order.id,
                                    'meli_order_item_id': mOrder.order_items[0]["order_item_id"],
                                    'meli_order_item_iva': mOrder.order_items[0]["order_item_iva"],
                                    'meli_order_item_variation_id': mOrder.order_items[0]["order_item_variation_id"],
                                    'product_id': product_related_obj.id,
                                    'product_uom_qty': mOrder.order_items[0]["quantity"],                                    
                                    'name': product_related_obj.display_name or mOrder.order_items[0]["order_item_title"],
                                }
                                saleorderline_item_fields[uom_field] = product_related_obj.uom_id.id
                                
                                if (mOrder.fee_amount):
                                    sorder_pack.meli_fee_amount = sorder_pack.meli_fee_amount + mOrder.fee_amount

                                # 26.318 (#caso-K13 B): el descuento del PACK prorrateado por el bruto de ESTE ítem
                                # (antes: el de la orden que disparó el sync, entero, en cada línea).
                                saleorderline_item_fields.update( mOrder._set_product_unit_price( product_related_obj, mOrder.order_items[0], config=config,
                                                                                                   items_total=_pack_gross or None, seller_discount=_pack_disc,
                                                                                                   sale_order=shipment.sale_order, iva_name=mOrder.order_items[0]["order_item_iva"] ) )

                                saleorderline_item_ids = saleorderline_obj.search( [('meli_order_item_id','=',saleorderline_item_fields['meli_order_item_id']),
                                                                                    ('meli_order_item_variation_id','=',saleorderline_item_fields['meli_order_item_variation_id']),
                                                                                    ('order_id','=',shipment.sale_order.id)] )

                                _adopted_line = False
                                if not saleorderline_item_ids:
                                    # 26.250 (#caso-K13 bug 6): adoptar la linea del mismo producto sin vinculo ML
                                    # (la deja el usuario al cancelar y reconfirmar el carrito) en vez de crear otra.
                                    saleorderline_item_ids = order._meli_adopt_unlinked_sale_line(sorder_pack, saleorderline_item_fields)
                                    _adopted_line = bool(saleorderline_item_ids)
                                if not saleorderline_item_ids:
                                    # 26.229: nunca agregar lineas a una venta de pack ya confirmada/bloqueada.
                                    if (sorder_pack.state in ('sale', 'done')) or ("locked" in sorder_pack._fields and sorder_pack.locked):
                                        _logger.warning("MELI: pack %s confirmado (state=%s): NO se agrega la linea del item %s desde la sincronizacion", sorder_pack.name, sorder_pack.state, saleorderline_item_fields['meli_order_item_id'])
                                        order._meli_note_line_not_added(sorder_pack, saleorderline_item_fields, config=config)
                                    elif mOrder.status in ('cancelled', 'invalid'):
                                        # 26.386 (#caso-K61 cliente D caso-K07): la sub-orden cancelada por ML no suma linea al carrito.
                                        _logger.info("MELI #caso-K61 pack %s: sub-orden %s cancelada, no se agrega linea.",
                                                     sorder_pack.name, mOrder.order_id)
                                    elif meli_prorate.pack_line_fits(sorder_pack.amount_total, sorder_pack.meli_paid_amount,
                                                                     float(mOrder.order_items[0]["unit_price"] or 0.0) * float(mOrder.order_items[0]["quantity"] or 0.0)):
                                        # 26.386 (#caso-K61): antes `amount_total < paid - cupon` dejaba afuera, en silencio, el
                                        # ultimo item mas barato que el cupon del carrito. Ahora entra si cabe en lo pagado.
                                        #_logger.info("Sale Order Pack Create line")
                                        saleorderline_item_ids = saleorderline_obj.create( saleorderline_obj._meli_ml_line_create_vals( saleorderline_item_fields ) )
                                    else:
                                        _line_amount = float(mOrder.order_items[0]["unit_price"] or 0.0) * float(mOrder.order_items[0]["quantity"] or 0.0)
                                        _skip_msg = ("MELI #caso-K61: NO se agrego la linea de la sub-orden %s (%s, $%.2f): "
                                                     "el pedido ya suma %.2f y lo pagado es %.2f. Revisar si el producto "
                                                     "se reemplazo a mano o si falta una linea.") % (
                                                     mOrder.order_id, mOrder.order_items[0]["order_item_title"], _line_amount,
                                                     sorder_pack.amount_total, sorder_pack.meli_paid_amount)
                                        _logger.warning(_skip_msg)
                                        meli_message_post(sorder_pack, _skip_msg, config=config,
                                                          once_key="595-linea-no-agregada-%s" % mOrder.order_id)
                                
                                
                                if saleorderline_item_ids and _adopted_line and ((sorder_pack.state in ('sale', 'done')) or ("locked" in sorder_pack._fields and sorder_pack.locked)):
                                    # 26.250: linea adoptada en un pack confirmado: solo se vincula, no se tocan impuestos.
                                    pass
                                elif saleorderline_item_ids:
                                    #_logger.info(saleorderline_item_ids:"+str(saleorderline_item_ids))
                                    #_logger.info(product_related_obj taxes_id:"+str(product_related_obj.taxes_id))
                                    #_logger.info(product_related_obj taxes_id:"+str(product_related_obj.taxes_id and product_related_obj.taxes_id.company_id))
                                    #_logger.info(saleorderline_item_ids tax:"+str(saleorderline_item_ids[tax_field]))
                                    #_logger.info(saleorderline_item_ids tax company_id:"+str(saleorderline_item_ids[tax_field].company_id))
                                    # [26.326] pack: la compania es la de sorder_pack (sorder esta vacio si el pack es nuevo)
                                    # — ver sale.order.line._meli_sync_line_taxes
                                    saleorderline_item_ids._meli_sync_line_taxes( product_related_obj, sorder_pack, tax_field )
                                    is_locked = ((sorder_pack and sorder_pack.state in ["done","sale"]) 
                                                or ("locked" in sorder_pack._fields and sorder_pack.locked))
                                    if (is_locked):
                                        #_logger.warning("Orden bloqueada no se puede actualizar linea de la orden")
                                        pass;
                                    else:
                                        #_logger.info("sale order line to write")
                                        # [#caso-K15, 26.316] solo lo que cambio + precio de ML restituido si lo pisan
                                        saleorderline_item_ids._meli_write_ml_line( saleorderline_item_fields, config=config )
                    else:
                        #_logger.info("partner receiver id not founded:"+str(ship_fields['receiver_id']))
                        pass;

        if (shipment):
            # FIX: Copy order.shipping_seller_cost to shipment BEFORE _update_sale_order_shipping_info
            # so that purchase_price on the delivery line is calculated with the actual seller cost.
            # shipping_seller_cost comes from payment charges_details (type="shipping" / name="shp_fulfillment")
            # and is set on the order during payment processing, which runs before fetch_shipment.
            # Previously this copy happened in orders.py AFTER fetch_shipment returned,
            # causing _update_sale_order_shipping_info to use shipping_seller_cost=0.
            if order and order.shipping_seller_cost:
                shipment.shipping_seller_cost = order.shipping_seller_cost

            # [26.483] el cobro no trajo el cargo de envio -> senders[].cost de /costs.
            shipment._meli_fill_seller_cost_from_senders( order, (ship_json or {}).get('senders_cost') )

            shipment._update_sale_order_shipping_info( order, meli=meli, config=config )

        return shipment

    def update_item( self, item=None ):
        shipment = self
        sitem = None
        if not item or not "order_id" in item or not "item_id" in item:
            return None

        #_logger.info("update shipment:"+str(item))
        if "variation_id" in item and item["variation_id"]:
            sitem = self.env["mercadolibre.shipment.item"].search([ ("shipment_id","=",shipment.id),("order_id","=",item["order_id"]), ("item_id","=",item["item_id"]), ("variation_id","=",item["variation_id"]) ],limit=1)
        else:
            sitem = self.env["mercadolibre.shipment.item"].search([ ("shipment_id","=",shipment.id),("order_id","=",item["order_id"]), ("item_id","=",item["item_id"])],limit=1)

        ifields = {
            "name": str(item["description"])+"-"+str(item["item_id"])+"-"+str(item["variation_id"])+"-"+str(item["order_id"]),
            "item_id": str(item["item_id"]),
            "variation_id": str(item["variation_id"]),
            "order_id": str(item["order_id"]),
            "shipment_id": shipment.id,
            "data": str(item)
        }
        #_logger.info("update shipment ifields:"+str(ifields))
        if sitem:
            sitem.write(ifields)
        else:
            sitem = self.env["mercadolibre.shipment.item"].create(ifields)
        return sitem

    # un caso (un cliente) -- estados del ENVIO que ya no cambian: no se vuelven a consultar.
    # not_delivered NO es terminal en general (returning_to_sender -> returned), salvo
    # con los substatus de cierre.
    _MELI_SHIP_TERMINAL = ("delivered", "cancelled")
    _MELI_SHIP_NOT_DELIVERED_CLOSED = ("returned", "returned_to_warehouse", "returned_and_destroyed")

    def _meli_ship_status_is_open(self):
        """un caso - True si el estado del envio todavia puede cambiar en ML."""
        self.ensure_one()
        st = self.status or ""
        if st in self._MELI_SHIP_TERMINAL:
            return False
        if st == "not_delivered" and (self.substatus or "") in self._MELI_SHIP_NOT_DELIVERED_CLOSED:
            return False
        return True

    def _meli_resync_status_vals(self, meli):
        """un caso - UN GET /shipments/<id> y devuelve los vals de ESTADO si cambio ({} si no).

        No escribe nada: quien llama aplica los vals en un cursor corto aparte (ver
        mercadolibre.orders._meli_apply_shipment_refresh). Es la parte de estado de
        fetch_shipment (status, substatus, fechas de status_history, last_updated,
        tracking) sin el resto (costos, items, direccion, venta), que no cambia con el
        avance del envio y que ya refresca fetch_shipment cuando la ORDEN cambia."""
        self.ensure_one()
        if not self.shipping_id or not meli or meli.access_token == "PASIVA":
            return {}
        response = meli.get("/shipments/" + str(self.shipping_id), {'access_token': meli.access_token})
        ship_json = response and response.json() or {}
        if not isinstance(ship_json, dict) or "error" in ship_json or not ship_json.get("status"):
            return {}
        new_status = ship_json.get("status") or ""
        new_substatus = ship_json.get("substatus") or ""
        if new_status == (self.status or "") and new_substatus == (self.substatus or ""):
            return {}
        vals = {
            "status": new_status,
            "substatus": new_substatus,
            "name": "MSO [" + str(self.shipping_id) + "] " + str(new_status) + "/" + str(new_substatus or None),
        }
        if ship_json.get("last_updated"):
            vals["last_updated"] = ml_datetime(ship_json["last_updated"])
        if ship_json.get("tracking_number") and not self.tracking_number:
            vals["tracking_number"] = ship_json["tracking_number"]
        sh = ship_json.get("status_history") or {}
        if isinstance(sh, dict) and sh:
            if "status_history_json" in self._fields:
                try:
                    vals["status_history_json"] = json.dumps(sh)
                except Exception:
                    pass
            for key in ("date_handling", "date_ready_to_ship", "date_shipped", "date_delivered",
                        "date_first_visit", "date_not_delivered", "date_returned", "date_cancelled"):
                if sh.get(key) and key in self._fields:
                    vals[key] = ml_datetime(sh[key])
        return vals

    def update( self, context=None, meli=None, config=None ):

        #_logger.info( "update: context: "+str(context)+ " meli: "+str(meli)+ " config: " +str(config) )

        self.fetch_shipment( self.order, meli=meli, config=config )

        return {}

    def shipment_query( self, meli=None, config=None ):

        company = self.env.user.company_id
        if not config:
            config = company
        if not meli:
            meli = self.env['meli.util'].get_new_instance(company)
            if meli.need_login():
                return meli.redirect_login()

        orders_obj = self.env['mercadolibre.orders']
        shipment_obj = self.env['mercadolibre.shipment']


        #orders_query = "/orders/search?seller="+config.mercadolibre_seller_id+"&sort=date_desc"

        # https://api.mercadolibre.com/shipment_labels?shipment_ids=<shipment_id>,<shipment_id>&response_type=pdf&access_token=
        # https://api.mercadolibre.com/shipments/<shipment_id>?access_token=<TOKEN>


        return {}

    def _meli_label_instance(self):
        """un caso: instancia de ML con la que se baja la etiqueta de ESTE envío (server-side).
        meli_oerp_multiple la pisa para usar la cuenta de la orden."""
        self.ensure_one()
        return self.env['meli.util'].get_new_instance(self.env.user.company_id)

    # la descarga de la etiqueta se separa de su escritura.
    #
    # Antes shipment_print bajaba el PDF y lo escribia en el mismo paso, dentro de la
    # transaccion del llamador. Desde un cron largo eso deja la llamada de red DENTRO de
    # la transaccion, y si otro cron toca el mismo envio mientras tanto la escritura choca
    # ('could not serialize access') y el rollback se lleva puesto el PDF ya bajado. ML,
    # en cambio, ya registro la impresion y avanza el envio (cross_docking: printed ->
    # in_packing_list / ready_for_pickup / in_hub). Medido en produccion: 30 de 30 envios
    # sin PDF tenian el choque a <= 3 s de su date_first_printed.
    #
    # _meli_label_fetch_vals hace SOLO la red y devuelve los vals; el que llama decide en
    # que transaccion los escribe. shipment_print sigue haciendo exactamente lo mismo.

    def _meli_label_print_mode(self, config=None):
        """Formato de etiqueta configurado: 'pdf' (default), 'zpl' o 'zpl_txt'."""
        print_mode = "pdf"
        if (config and "mercadolibre_shipment_print_guide" in config._fields):
            if (config and "mercadolibre_shipment_print_guide_mode" in config._fields):
                print_mode = config["mercadolibre_shipment_print_guide_mode"] or "pdf"
        return print_mode

    def _meli_label_url(self, print_mode="pdf", meli=None):
        """URL de la etiqueta contra el host de meli_api_url. Con `meli`, el de esa instancia;
        sin instancia, el que resuelve la compañía del usuario (mismo criterio de Nivel de seguridad)."""
        self.ensure_one()
        response_type = "zpl2" if print_mode in ('zpl', 'zpl_txt') else "pdf"
        path = "shipment_labels?shipment_ids=" + str(self.shipping_id) + "&response_type=" + response_type
        if meli is None:
            host = self.env['meli.util']._meli_resolve_api_host(self.env.user.company_id)[0]
            return str(host).rstrip("/") + "/" + path
        return meli_instance_url(meli, path)

    def _meli_label_fetch_vals(self, access_token, print_mode="pdf", download_url=None, meli=None):
        """Baja la etiqueta de ML y devuelve los vals a escribir. NO escribe nada.

        Levanta la excepcion de red/HTTP si ML no la entrega: el llamador decide si eso
        cuenta como intento fallido.
        """
        self.ensure_one()
        shipping_id = str(self.shipping_id)
        download_url = download_url or self._meli_label_url(print_mode, meli=meli)
        _session = meli_instance_session(meli) if meli is not None else None
        vals = {}
        if print_mode == 'pdf':
            data = _meli_label_download(download_url, access_token, session=_session)
            vals["pdf_filename"] = "Shipment_" + shipping_id + ".pdf"
            vals["pdf_file"] = base64.b64encode(data)
            # Generar preview JPG (solo si pdf2image está disponible)
            if PDF2IMAGE_AVAILABLE:
                try:
                    images = convert_from_bytes(data, dpi=300, fmt='jpg')
                    if len(images) > 0:
                        for image in images:
                            image_filename = "/tmp/%s-page%d.jpg" % ("Shipment_" + shipping_id, images.index(image))
                            image.save(image_filename, "JPEG")
                            if images.index(image) == 0:
                                imgdata = urlopen("file://" + image_filename).read()
                                vals["pdfimage_file"] = base64.b64encode(imgdata)
                                vals["pdfimage_filename"] = "Shipment_" + shipping_id + ".jpg"
                except Exception as img_e:
                    _logger.debug("Error generating PDF preview: %s", str(img_e))

        if print_mode in ('zpl', 'zpl_txt'):
            data = _meli_label_download(download_url, access_token, session=_session)
            is_zip = data[:2] == b'PK'
            if print_mode == 'zpl_txt':
                # ML entrega la etiqueta ZPL2 dentro de un ZIP. En modo
                # "ZPL (txt)" se extrae el contenido plano del zip y se guarda
                # como .zpl directo (sin el empaquetado). Si ML ya devolviera
                # ZPL plano, se usa tal cual.
                if is_zip:
                    try:
                        with zipfile.ZipFile(io.BytesIO(data)) as zf:
                            # 26.673: el zip puede traer además un PDF de control
                            member = _labels.zpl_member(zf)
                            if member:
                                data = zf.read(member)
                    except Exception as zerr:
                        _logger.warning("No se pudo extraer ZPL del zip para %s: %s", shipping_id, zerr)
                vals["pdf_filename"] = "Shipment_"+shipping_id+".zpl"
            else:
                # "ZPL (zip)": se conserva el paquete tal cual lo entrega ML.
                vals["pdf_filename"] = "Shipment_"+shipping_id+(".zip" if is_zip else ".zpl")
            vals["pdf_file"] = base64.b64encode(data)
        # 26.673: ML la da por impresa desde esta descarga; queda anotado que la bajó Odoo, no una persona.
        if vals and self.substatus == 'ready_to_print' and not self.meli_label_downloaded_date:
            vals["meli_label_downloaded_date"] = fields.Datetime.now()
        return vals

    def shipment_print( self, meli=None, config=None, include_ready_to_print=None ):

        context = self.env.context
        company = self.env.user.company_id

        shipment= self
        shipment.update()

        if not meli:
            meli = self.env['meli.util'].get_new_instance( company )

        ship_report = { 'message': '', 'access_token': meli.access_token }
        print_mode = shipment._meli_label_print_mode(config)

        if (shipment and shipment.status=="ready_to_ship"):

            download_url = shipment._meli_label_url(print_mode, meli=meli)
            shipment.pdf_link = download_url

            if (shipment.substatus=="printed" or include_ready_to_print):

                try:
                    vals = shipment._meli_label_fetch_vals(meli.access_token, print_mode, download_url, meli=meli)
                    if vals:
                        shipment.write(vals)
                except Exception as e:
                    _logger.info("Exception!")
                    _logger.info(e, exc_info=True)
                    #return warningobj.info( title='Impresión de etiquetas: Error descargando guias', message=download_url )
                    if (print_mode=='pdf'):
                        ship_report['message'] = "Error descargando pdf:" + str(shipment.shipping_id) + " - Status: " + str(shipment.status) + " - SubStatus: " + str(shipment.substatus)+'<a href="'+download_url+'" target="_blank"><strong><u>Descargar PDF</u></strong></a>'
                    if (print_mode in ('zpl','zpl_txt')):
                        ship_report['message'] = "Error descargando zpl:" + str(shipment.shipping_id) + " - Status: " + str(shipment.status) + " - SubStatus: " + str(shipment.substatus)+'<a href="'+download_url+'" target="_blank"><strong><u>Descargar PDF</u></strong></a>'

                    #sep = "<br>"+"\n"

        else:
            ship_report['message'] = str(shipment.shipping_id) + " - Status: " + str(shipment.status) + " - SubStatus: " + str(shipment.substatus)
            #sep = "<br>"+"\n"

        return ship_report



class AccountInvoice(models.Model):
    _inherit = acc_inv_model

    @api.model
    def _get_shipment(self):
        ret = {}
        ret["shipping_id"] = ''
        ret["pdfimage_filename"] = ''
        ret["pdfimage_file"] = ''
        ret["receiver_address_name"] = ''
        ret["receiver_address_line"] = ''
        ret["receiver_address_phone"] = ''
        ret["receiver_city"] = ''
        ret["receiver_state"] = ''
        ret["tracking_method"] = ''
        if (self.origin):
            order = self.env["sale.order"].search([('name','=',self.origin)])
            if (order.id):
                #_logger.info("Order found in _get_shipment:"+str(order.name))
                #if (order.meli_order_id)
                if (order.meli_shipment):
                    shipment = order.meli_shipment
                    ret["shipping_id"] = order.meli_shipment.shipping_id
                    ret["pdfimage_filename"] = shipment.pdfimage_filename
                    ret["pdfimage_file"] = shipment.pdfimage_file
                    ret["receiver_address_name"] = shipment.receiver_address_name
                    ret["receiver_address_line"] = shipment.receiver_address_line
                    ret["receiver_address_phone"] = (shipment.receiver_address_phone and not "XXXX" in shipment.receiver_address_phone and shipment.receiver_address_phone)
                    ret["receiver_city"] = shipment.receiver_city
                    ret["receiver_state"] = shipment.receiver_state
                    ret["tracking_method"] = shipment.tracking_method

                    ret["items"] = []
                    for order_item in shipment.order.order_items:
                        ret["items"].append({'quantity':order_item.quantity, 'name': order_item.posting_id.product_id.name})

                else:
                    #_logger.info("No meli_shipping_id found for:"+str(order.meli_shipping_id))
                    pass;
            else:
                #_logger.info("No order found for:"+str(self.origin))
                pass;
        return ret

    @api.model
    def _get_meli_shipment(self):
        ret = False
        if (self.origin):
            order = self.env["sale.order"].search([('name','=',self.origin)])
            if (order.id):
                #_logger.info("Order found in _get_shipment:"+str(order.name))
                #if (order.meli_order_id)
                if (order.meli_shipment):
                    return order.meli_shipment

        return ret
