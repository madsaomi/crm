from django.contrib.auth.forms import AuthenticationForm

from apps.core.messages import INVALID_LOGIN


class SignInForm(AuthenticationForm):
    error_messages = {"invalid_login": INVALID_LOGIN, "inactive": INVALID_LOGIN}
