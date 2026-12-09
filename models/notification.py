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

import os
import json
import logging
_logger = logging.getLogger(__name__)

import requests
from datetime import datetime, timedelta

from odoo import fields, models, api
from odoo.tools.translate import _
from odoo import tools

from . import versions
from .versions import *

import hashlib
import random

#https://api.mercadolibre.com/questions/search?item_id=MLA<id>
#https://api.mercadolibre.com/myfeeds?app_id=<app_id>&offset=1&limit=5&access_token=<TOKEN>
#
#{
#      "_id": "5dc1f402b5365146406663c0",
#      "resource": "/items/MLC<id>",
#      "user_id": 387126569,
#      "topic": "items",
#      "application_id": <app_id>,
#      "attempts": 1,
#      "sent": "2019-11-05T22:13:22.377Z",
#      "received": "2019-11-05T22:13:22.354Z",
#      "request": {},
#      "response": {}
#},

class MercadolibreNotification(models.Model):
    _name = "mercadolibre.notification"
    _description = "Notificaciones en MercadoLibre"
    _rec_name = 'notification_id'

    notification_id = fields.Char(string='Notification Id',required=True,index=True)
    application_id = fields.Char(string='Application Id', index=True)
    user_id = fields.Char(string='User Id')
    topic = fields.Char(string='Topic', index=True)
    sent = fields.Datetime(string='Sent')
    received = fields.Datetime(string='Received', index=True)
    resource = fields.Char(string="Resource", index=True)
    attempts = fields.Integer(string='Attempts')
    parameters = fields.Text(string="Parameters")

    state = fields.Selection([
		("RECEIVED","Notification received."),
		("PROCESSING","Processing notification."),
        ("FAILED","Notification process with errors"),
		("SUCCESS","Notification processed.")
		], string='Notification State', index=True )
    processing_started = fields.Datetime( string="Processing started" )
    processing_ended = fields.Datetime( string="Processing ended" )
    processing_errors = fields.Text( string="Processing Errors log" )
    processing_logs = fields.Text( string="Processing Logs" )
    last_json_response = fields.Text( string="Last JSON Response", help="Último JSON recibido de la API de MercadoLibre" )
    company_id = fields.Many2one("res.company",string="Company",index=True)
    seller_id = fields.Many2one("res.users",string="Seller")

    _unique_notification_id = versions.UniqueIndex('notification_id', message='Notification Id must be unique!')
    _sql_constraints = versions.sql_constraints_if_no_unique_index([
        #('ref_uniq', 'notification_id, application_id, user_id, topic', 'Notification Id must be unique!'),
        ('unique_notification_id', 'notification_id', 'Notification Id must be unique!'),
    ])

    # 26.338 (#caso-K58 sigue): el GC corre dentro del autovacuum diario y NO puede bloquear ni esperar a nadie.
    # Staging caso-K45 (19.0, 29-oct): SerializationFailure en el DELETE por lotes de 1000 mientras el cron 177
    # (meli_oerp_multiple cron_order_notifications) marcaba duplicados; en prod el que pierde puede ser
    # el cron de ventas. Ahora: candidatos por SQL plano con tope, lotes FOR UPDATE SKIP LOCKED que
    # re-chequean las condiciones, savepoint por lote (y fila a fila si el lote choca), lock_timeout
    # corto, y se excluye el working set del cron de ordenes. Sin commits: lo hace el autovacuum.
    _GC_BATCH_SIZE = 500
    _GC_MAX_BATCHES = 20
    _GC_LOCK_TIMEOUT = '2s'
    _GC_RECENT_HOURS = 24
    _GC_ORDER_MAX_ATTEMPTS = 24  # = MELI_ORDER_NOTI_MAX_ATTEMPTS de meli_oerp_multiple (cron 177)

    # Condiciones de borrado (alias n). Se evalúan al elegir candidatos y OTRA VEZ al bloquear.
    # 26.641 (un cliente, staging): el NOT EXISTS correlacionado por resource era CUADRÁTICO — con un resource
    # repetido 22.308 veces (internal jobs `meli_update_remote_stock #0/0`) el planner hacía nested loop
    # sobre el índice de resource y visitaba todas las hermanas por cada fila: la query de candidatos no
    # terminaba (staging cortada a los 66 s; banco de más de 150.000 filas: 58 s serial). Ahora se arma UNA vez el
    # conjunto (chico) de resources con trabajo vivo y se excluye con anti-join por hash: 0,1 s.
    # Equivalencia exacta: n candidato ya es SUCCESS/FAILED no reintentable ⇒ n nunca es "vivo" ⇒ el
    # viejo `s.id <> n.id` era redundante. resource NULL: no matchea nada ⇒ sigue siendo candidato
    # (por eso NOT EXISTS y no NOT IN). Probado: mismo conjunto de ids sobre más de 150.000 filas + casos borde.
    _GC_WHERE = """
        n.state IN ('SUCCESS', 'FAILED')
        AND COALESCE(n.received, n.create_date) < %(limit_dt)s
        AND COALESCE(n.write_date, n.create_date) < %(recent_dt)s
        AND NOT (n.state = 'FAILED' AND n.topic = 'orders_v2'
                 AND COALESCE(n.attempts, 0) < %(max_attempts)s)
        AND NOT EXISTS (
            SELECT 1 FROM (
                SELECT DISTINCT s.resource FROM mercadolibre_notification s
                 WHERE s.resource IS NOT NULL
                   AND (s.state IN ('RECEIVED', 'PROCESSING')
                        OR (s.state = 'FAILED' AND s.topic = 'orders_v2'
                            AND COALESCE(s.attempts, 0) < %(max_attempts)s))) live
             WHERE live.resource = n.resource)
    """

    def _gc_meli_delete_chunk(self, ids, params):
        """Borra las filas de `ids` que se puedan bloquear YA y sigan cumpliendo las condiciones.
        Corre en un savepoint propio; si choca (lock / serialización / deadlock) lo deshace y
        devuelve None para que el llamador decida (saltear o ir fila a fila)."""
        import psycopg2.errors as pg_errors
        cr = self.env.cr
        skip = (pg_errors.LockNotAvailable, pg_errors.SerializationFailure, pg_errors.DeadlockDetected)
        try:
            with cr.savepoint(flush=False):
                # _GC_WHERE es una constante de clase con parámetros %(..)s: sin datos externos
                cr.execute(  # pylint: disable=sql-injection
                    "SELECT n.id FROM mercadolibre_notification n WHERE n.id = ANY(%(ids)s) AND "
                    + self._GC_WHERE + " FOR UPDATE OF n SKIP LOCKED",
                    dict(params, ids=list(ids)), log_exceptions=False)
                locked = [r[0] for r in cr.fetchall()]
                if not locked:
                    return 0
                cr.execute("DELETE FROM mercadolibre_notification WHERE id = ANY(%(ids)s)",
                           {'ids': locked}, log_exceptions=False)
                return cr.rowcount
        except skip as e:
            _logger.info("_gc_meli_notifications: lote de %s salteado (%s)", len(ids), type(e).__name__)
            return None

    @api.autovacuum
    def _gc_meli_notifications(self, batch_size=None, max_batches=None):
        """Retención (#caso-K58): borra notificaciones TERMINADAS (SUCCESS/FAILED) más viejas que
        ICP meli_oerp.notification_days (default 90; 0 = no borrar). Nunca toca RECEIVED/PROCESSING
        (meli_oerp_multiple guarda en processing_logs datos de trabajo: internal_job / sales).
        26.338: nunca bloquea ni espera. Tampoco toca el working set del cron de órdenes: FAILED
        orders_v2 reintentables, notificaciones de un resource con hermanas vivas, ni nada escrito
        en las últimas 24 h. Lo que choca se saltea y lo toma la próxima vuelta."""
        try:
            days = int(self.env['ir.config_parameter'].sudo().get_param('meli_oerp.notification_days', 90))
        except (TypeError, ValueError):
            days = 90
        if days <= 0:
            return 0
        batch_size = int(batch_size or self._GC_BATCH_SIZE)
        max_batches = int(max_batches or self._GC_MAX_BATCHES)
        now = fields.Datetime.now()
        params = {
            'limit_dt': now - timedelta(days=days),
            'recent_dt': now - timedelta(hours=self._GC_RECENT_HOURS),
            'max_attempts': self._GC_ORDER_MAX_ATTEMPTS,
        }
        cr = self.env.cr
        self.env['mercadolibre.notification'].flush_model()
        cr.execute("SELECT n.id FROM mercadolibre_notification n WHERE " + self._GC_WHERE  # pylint: disable=sql-injection
                   + " ORDER BY n.id LIMIT %(cap)s", dict(params, cap=batch_size * max_batches))
        ids = [r[0] for r in cr.fetchall()]
        if not ids:
            return 0
        cr.execute("SHOW lock_timeout")
        prev_lock_timeout = cr.fetchone()[0]
        cr.execute("SELECT set_config('lock_timeout', %s, true)", (self._GC_LOCK_TIMEOUT,))
        total = skipped = 0
        try:
            for i in range(0, len(ids), batch_size):
                chunk = ids[i:i + batch_size]
                done = self._gc_meli_delete_chunk(chunk, params)
                if done is None and len(chunk) > 1:
                    # el lote chocó: fila a fila, para no perder todo el lote por una sola
                    done = 0
                    for one in chunk:
                        d = self._gc_meli_delete_chunk([one], params)
                        if d is None:
                            skipped += 1
                        else:
                            done += d
                elif done is None:
                    skipped += 1
                    done = 0
                total += done
        finally:
            cr.execute("SELECT set_config('lock_timeout', %s, true)", (prev_lock_timeout,))
            self.env['mercadolibre.notification'].invalidate_model()
        if total or skipped:
            _logger.info("_gc_meli_notifications: %s notificaciones terminadas anteriores a %s borradas "
                         "(%s días; %s salteadas por estar en uso)", total, params['limit_dt'], days, skipped)
        return total

    def _prepare_values(self, values):
        company = self.env.user.company_id
        seller_id = None
        if company.mercadolibre_seller_user:
            seller_id = company.mercadolibre_seller_user.id
        vals = {
            "notification_id": values["_id"],
            "application_id": values["application_id"],
            "user_id": values["user_id"],
            "topic": values["topic"],
            "resource": values["resource"],
            "received": ml_datetime(values["received"]),
            "sent": ml_datetime(values["sent"]),
            "attempts": values["attempts"],
            "state": "RECEIVED",
            'company_id': company.id,
            'seller_id': seller_id
        }
        if "processing_started" in values:
            vals["processing_started"] = values["processing_started"]
        return vals

    def fetch_lasts(self, data=False, company=None):
        if not company:
            company = self.env.user.company_id
        _logger.info("fetch_lasts: "+str(company.name))
        _logger.info("user: "+str(self.env.user.name))
        if company.mercadolibre_seller_user:
            _logger.info("seller user: "+str(company.mercadolibre_seller_user.name))
        meli_util_model = self.env['meli.util']
        meli = meli_util_model.get_new_instance(company)
        ACCESS_TOKEN = company.mercadolibre_access_token
        REFRESH_TOKEN = company.mercadolibre_refresh_token

        messages = []

        try:
            if data:
                if str(company.mercadolibre_client_id) != str(data["application_id"]):
                    return {"error": "company.mercadolibre_client_id and application_id does not match!", "status": "520" }

                if (not "_id" in data):
                    date_time = ml_datetime( str( datetime.now() ) )
                    base_str = str(data["application_id"]) + str(data["user_id"]) + str(date_time)
                    hash = hashlib.md5()
                    hash.update( base_str.encode() )
                    hexhash = str("n")+hash.hexdigest()
                    data["_id"] = hexhash
                messages.append(data)

            #must upgrade to /missed_feeds
            #response = meli.get("/myfeeds", {'app_id': company.mercadolibre_client_id,'offset': 1, 'limit': 10,'access_token':meli.access_token} )
            #rjson = response.json()

            #if ("messages" in rjson):
            #    for n in rjson["messages"]:
            #        messages.append(n)

        except Exception as e:
            _logger.error("Error connecting to Meli, myfeeds")
            _logger.info(e, exc_info=True)
            return {"error": "Error connecting to Meli.", "status": "520" }

        #process all notifications
        for n in messages:
            try:
                if ("_id" in n):
                    if (n["topic"]=="questions"):
                        nn = self.search([('notification_id','=',n["_id"])])
                        if (len(nn)==0):
                            vals = self._prepare_values(values=n)
                            noti = self.create(vals)
                            _logger.info("Created new QUESTION notification")
                            if (noti):
                                noti._process_notification_question()

                    if (n["topic"] in ["order","created_orders","orders_v2"]):
                        nn = self.search([('notification_id','=',n["_id"])])
                        if (len(nn)==0):
                            vals = self._prepare_values(values=n)
                            noti = self.create(vals)
                            _logger.info("Created new ORDER notification.")
                            if (noti):
                                noti._process_notification_order()

                    if (n["topic"]=="items"):
                        nn = self.search([('notification_id','=',n["_id"])])
                        if (len(nn)==0):
                            vals = self._prepare_values(values=n)
                            noti = self.create(vals)
                            _logger.info("Created new ITEM notification.")
                            if (noti):
                                noti._process_notification_item()

                    if (n["topic"] in ["payments"]):
                        nn = self.search([('notification_id','=',n["_id"])])
                        if (len(nn)==0):
                            vals = self._prepare_values(values=n)
                            noti = self.create(vals)
                            _logger.info("Created new PAYMENT notification.")

            except Exception as e:
                _logger.error("Error creating notification.")
                _logger.info(e, exc_info=True)
                return {"error": "Error creating notification.", "status": "520" }

        self.process_notifications(limit=1)

        #ok send ACK 200
        return ""

    def _process_notification_question(self):
        #_logger.info("_process_notification_question")

        company = self.env.user.company_id
        meli_util_model = self.env['meli.util']
        meli = meli_util_model.get_new_instance(company)
        ACCESS_TOKEN = company.mercadolibre_access_token
        REFRESH_TOKEN = company.mercadolibre_refresh_token

        for noti in self:

            noti.state = 'PROCESSING'
            #noti.attempts+= 1
            noti.processing_started = ml_datetime(str(datetime.now()))

            try:
                questions = meli.get(""+str(noti.resource), {'access_token':meli.access_token} )
                qjson =  questions.json()
                if ('error' in qjson):
                    noti.state = 'FAILED'
                    noti.processing_errors = str( ('message' in qjson and qjson['message']) or qjson['error'])
                if ("item_id" in qjson):
                    posting = self.env["mercadolibre.posting"].search([('meli_id','=',qjson["item_id"])])
                    if (posting and len(posting)):
                        rsjson = posting.posting_query_questions()
                        if ('error' in rsjson):
                            noti.state = 'FAILED'
                            noti.processing_errors = str( ('message' in rsjson and rsjson['message']) or rsjson['error'] )
                        else:
                            noti.state = 'SUCCESS'
                            noti.processing_errors = str(rsjson)
                    else:
                        noti.state = 'FAILED'
                        noti.processing_errors = str( "Posting not found related to question" )
            except Exception as E:
                noti.state = 'FAILED'
                noti.processing_errors = str(E)
            finally:
                noti.processing_ended = ml_datetime(str(datetime.now()))

    def _process_notification_order(self):
        #_logger.info("_process_notification_order")

        company = self.env.user.company_id
        meli_util_model = self.env['meli.util']
        meli = meli_util_model.get_new_instance(company)
        ACCESS_TOKEN = company.mercadolibre_access_token
        REFRESH_TOKEN = company.mercadolibre_refresh_token

        for noti in self:

            noti.state = 'PROCESSING'
            #noti.attempts+= 1
            noti.processing_started = ml_datetime(str(datetime.now()))

            try:
                res = meli.get(""+str(noti.resource), {'access_token':meli.access_token} )
                ojson =  res.json()
                _logger.debug(ojson)

                # Guardar último JSON de respuesta
                noti.last_json_response = json.dumps(ojson, indent=2, ensure_ascii=False, default=str) if ojson else None

                if (ojson and 'error' in ojson):
                    noti.state = 'FAILED'
                    noti.processing_errors = str(ojson['error'])
                if (ojson and "id" in ojson):

                    morder = self.env["mercadolibre.orders"].search( [('order_id','=',ojson["id"])], limit=1 )

                    _logger.info(str(morder))
                    pdata = { "id": False, "order_json": ojson }

                    if (morder and len(morder)):
                        pdata["id"] =  morder.id

                    # Skip invoice validation on notifications to avoid AFIP concurrent numbering issues
                    rsjson = morder.with_context(meli_skip_invoice_validation=True).orders_update_order_json( pdata )
                    _logger.debug("rsjson:"+str(rsjson))

                    if (rsjson and 'error' in rsjson and meli_is_update_forbidden_error(rsjson)):
                        # 26.309 (caso-K02): venta bloqueada (meli_update_forbidden) => no es un fallo y
                        # reintentar no cambia nada: se cierra sin reintento.
                        noti.state = 'SUCCESS'
                        noti.processing_errors = "Skipped: venta bloqueada para actualizar desde ML (meli_update_forbidden)"
                    elif (rsjson and 'error' in rsjson):
                        noti.state = 'FAILED'
                        noti.processing_errors = str(rsjson['error'])
                    else:
                        noti.state = 'SUCCESS'
                        noti.processing_errors = str(rsjson)

            except Exception as E:
                noti.state = 'FAILED'
                noti.processing_errors = str(E)
                _logger.error("_process_notification_order:"+str(E))
            finally:
                noti.processing_ended = ml_datetime(str(datetime.now()))

    def _process_notification_item(self):
        """Process item notification to update publication status."""
        #_logger.info("_process_notification_item")

        company = self.env.user.company_id
        meli_util_model = self.env['meli.util']
        meli = meli_util_model.get_new_instance(company)

        for noti in self:

            noti.state = 'PROCESSING'
            noti.processing_started = ml_datetime(str(datetime.now()))

            try:
                # Resource format: /items/MLA<id>
                resource = str(noti.resource)
                if not resource.startswith('/items/'):
                    noti.state = 'FAILED'
                    noti.processing_errors = f"Invalid item resource format: {resource}"
                    continue

                meli_id = resource.replace('/items/', '')

                # Fetch item data from ML API with include_attributes=all
                response = meli.get(resource, {'access_token': meli.access_token, 'include_attributes': 'all'})
                item_json = response.json()

                # Guardar último JSON de respuesta
                noti.last_json_response = json.dumps(item_json, indent=2, ensure_ascii=False, default=str) if item_json else None

                if 'error' in item_json:
                    noti.state = 'FAILED'
                    noti.processing_errors = str(item_json.get('message', item_json.get('error', 'Unknown error')))
                    continue

                # Find binding by meli_id
                binding = None
                # Try meli_oerp_multiple binding first
                if 'mercadolibre.product' in self.env:
                    binding = self.env['mercadolibre.product'].search([('meli_id', '=', meli_id)], limit=1)

                if binding:
                    # Use the new method from binding model
                    result = binding.process_item_notification(item_json=item_json, meli=meli)
                    if result.get('error'):
                        noti.state = 'FAILED'
                        noti.processing_errors = str(result['error'])
                    else:
                        noti.state = 'SUCCESS'
                        noti.processing_logs = f"Status updated: {result.get('status', 'N/A')} ({result.get('sub_status', '')})"
                else:
                    # Try meli_oerp posting model
                    if 'mercadolibre.posting' in self.env:
                        posting = self.env['mercadolibre.posting'].search([('meli_id', '=', meli_id)], limit=1)
                        if posting:
                            # Update status on legacy posting model
                            new_status = item_json.get('status', '')
                            if new_status and hasattr(posting, 'meli_status'):
                                posting.meli_status = new_status
                            noti.state = 'SUCCESS'
                            noti.processing_logs = f"Posting status: {new_status}"
                        else:
                            noti.state = 'FAILED'
                            noti.processing_errors = f"No binding found for item: {meli_id}"
                    else:
                        noti.state = 'FAILED'
                        noti.processing_errors = f"No binding found for item: {meli_id}"

            except Exception as E:
                noti.state = 'FAILED'
                noti.processing_errors = str(E)
                _logger.error("_process_notification_item:" + str(E))
            finally:
                noti.processing_ended = ml_datetime(str(datetime.now()))

    def process_notification(self):
        #_logger.info("_process_notification")

        company = self.env.user.company_id
        meli_util_model = self.env['meli.util']
        meli = meli_util_model.get_new_instance(company)
        ACCESS_TOKEN = company.mercadolibre_access_token
        REFRESH_TOKEN = company.mercadolibre_refresh_token

        for noti in self:

            if (noti.topic and len(noti.topic)):

                if (noti.topic in ["questions"]):
                    noti._process_notification_question()

                if (noti.topic in ["order","created_orders","orders_v2"]):
                    noti._process_notification_order()

                if (noti.topic in ["items"]):
                    noti._process_notification_item()

    def process_notifications(self, limit=None):
        #process all
        _logger.info("Processing received notifications #")
        received = None
        if (limit==None):
            received = self.search([('topic','like','orders_v2'),('state','=','RECEIVED')], order='id desc', limit=10)
        else:
            received = self.search([('topic','like','orders_v2'),('state','=','RECEIVED')], order='id desc', limit=1)

        if (received and len(received)):
            _logger.info( "#" + str(len(received)) )
            for noti in received:
                noti.process_notification()

    def start_internal_notification(self, internals):
        noti = None
        date_time = ml_datetime( str( datetime.now() ) )
        base_str = str(internals["application_id"]) + str(internals["user_id"]) + str(date_time)

        hash = hashlib.md5()
        hash.update( base_str.encode() )
        hexhash = str("i-")+hash.hexdigest()+str("#")+str(int(random.random()*900000+100000))

        internals["processing_started"] = date_time
        internals["_id"] = hexhash
        internals["received"] = date_time
        internals["sent"] = date_time
        internals["attempts"] = 1
        internals["state"] = "RECEIVED"

        vals = self._prepare_values(values=internals)
        if vals:
            noti = self.sudo().create(vals)

        return  noti

    def stop_internal_notification(self, errors="", logs=""):
        self.processing_ended = ml_datetime( str( datetime.now() ) )
        self.processing_errors = str(errors)
        self.processing_logs = str(logs)
        self.state = 'SUCCESS'
