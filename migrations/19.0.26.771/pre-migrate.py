# -*- coding: utf-8 -*-
# 26.771: la plantilla «Meli Error» usaba ${...}, que Odoo 15+ no interpreta: el correo salía a la dirección
# literal "${object.email}". Es noupdate, así que en una base instalada se corrige acá. Sólo se cambian los
# campos que todavía tienen ${...}; lo que alguien haya reescrito no se toca.
import json
import os

from lxml import etree


def migrate(cr, version):
    if not version:
        return
    cr.execute("SELECT res_id FROM ir_model_data WHERE module='meli_oerp' AND name='meli_cron_error_mailer' AND model='mail.template'")
    row = cr.fetchone()
    if not row:
        return
    path = os.path.join(os.path.dirname(__file__), '..', '..', 'data', 'error_template_data.xml')
    record = etree.parse(os.path.abspath(path)).find(".//record[@id='meli_cron_error_mailer']")
    new = {f.get('name'): f.text for f in record.findall('field') if f.text}
    cr.execute("SELECT email_from, email_to, subject::text, body_html::text FROM mail_template WHERE id=%s", row)
    old = cr.fetchone()
    if not old:
        return
    for name, value in zip(('email_from', 'email_to', 'subject', 'body_html'), old):
        if '${' not in (value or ''):
            continue
        if name in ('subject', 'body_html'):    # traducibles: las traducciones nuevas entran con el módulo
            cr.execute('UPDATE mail_template SET "%s"=%%s::jsonb WHERE id=%%s' % name, (json.dumps({'en_US': new[name]}), row[0]))
        else:
            cr.execute('UPDATE mail_template SET "%s"=%%s WHERE id=%%s' % name, (new[name], row[0]))
    cr.execute("UPDATE mail_template SET lang=%s WHERE id=%s AND coalesce(lang, '')=''", (new['lang'], row[0]))
