-- 26.663: una base neutralizada (staging/duplicado) NUNCA hereda el opt-in
-- «Permitir renovar el token en base de prueba» del modo mono-cuenta.
DELETE FROM ir_config_parameter
 WHERE key = 'meli_oerp.allow_refresh_neutralized';
