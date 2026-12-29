-- =====================================================================
-- 073_wechat_bind_avatar.sql — 小程序一键登录：微信绑定记录补充头像（PostgreSQL）
-- wechat_bind 增 avatar_url：小程序 chooseAvatar 头像地址与 openid/昵称/user_id
-- 一并存储；手机号关联见 auth_user.mobile（同手机号跨端共用 user_id）。
-- =====================================================================

BEGIN;

ALTER TABLE wechat_bind ADD COLUMN IF NOT EXISTS avatar_url TEXT NOT NULL DEFAULT '';

INSERT INTO schema_migrations (version) VALUES ('073')
    ON CONFLICT (version) DO NOTHING;

COMMIT;
