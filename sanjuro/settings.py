from sqlalchemy import select

from .models import Setting

SIGNUP_ENABLED = "signup_enabled"
DEFAULT_SIGNUP_ROLE = "default_signup_role"


def get_setting(db, key, default=None):
    value = db.scalar(select(Setting.value).where(Setting.key == key))
    return default if value is None else value


def set_setting(db, key, value):
    setting = db.get(Setting, key)
    if setting is None:
        db.add(Setting(key=key, value=value))
    else:
        setting.value = value


def signup_enabled(db):
    return get_setting(db, SIGNUP_ENABLED, "false") == "true"
