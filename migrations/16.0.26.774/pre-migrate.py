# -*- coding: utf-8 -*-
# 26.774: el aviso de desconexión va en el idioma de quien lo recibe. La plantilla es noupdate: se cambia sólo si
# conserva el valor de 26.771.


def migrate(cr, version):
    if not version:
        return
    cr.execute("""
        UPDATE mail_template SET lang = %s
         WHERE lang = %s AND id IN (SELECT res_id FROM ir_model_data
                                     WHERE module = 'meli_oerp' AND name = 'meli_cron_error_mailer' AND model = 'mail.template')
    """, ("{{ ctx.get('meli_lang') or object.partner_id.lang or '' }}", "{{ object.partner_id.lang or '' }}"))
