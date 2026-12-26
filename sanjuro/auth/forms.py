from flask_wtf import FlaskForm
from wtforms import EmailField, PasswordField, StringField
from wtforms.validators import DataRequired, Email, Length

from .passwords import MAX_LENGTH, MIN_LENGTH


def _strip(value):
    return value.strip() if isinstance(value, str) else value


class LoginForm(FlaskForm):
    # Signing in takes the account's email and password, nothing else.
    identifier = EmailField(
        "Email",
        filters=[_strip],
        validators=[DataRequired("Enter your email."), Length(max=254)],
    )
    password = PasswordField(
        "Password",
        validators=[DataRequired("Enter your password."), Length(max=MAX_LENGTH)],
    )


class SignupForm(FlaskForm):
    email = EmailField(
        "Email",
        filters=[_strip],
        validators=[
            DataRequired("Enter your email."),
            Length(max=254),
            Email("Enter a valid email address.", check_deliverability=False),
        ],
    )
    password = PasswordField(
        "Password",
        validators=[
            DataRequired("Choose a password."),
            Length(
                min=MIN_LENGTH,
                max=MAX_LENGTH,
                message=f"Passwords need at least {MIN_LENGTH} characters.",
            ),
        ],
    )
    # The first profile's name; empty means the email's user part (`accounts.name_for`).
    name = StringField("Profile name", filters=[_strip], validators=[Length(max=20, message="Profile names are 1 to 20 characters.")])
