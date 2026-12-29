-- 073_wechat_bind_avatar.sql — 小程序一键登录：微信绑定记录补充头像（SQLite）

BEGIN;

ALTER TABLE wechat_bind ADD COLUMN avatar_url TEXT NOT NULL DEFAULT '';

INSERT OR IGNORE INTO schema_migrations (version) VALUES ('073');

COMMIT;
