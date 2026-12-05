"""Messages shared by the CRM sign-in and the Django admin sign-in."""

from django.utils.translation import gettext_lazy as _

# The same answer for a wrong password and a locked account: it tells nothing
# about which usernames exist.
INVALID_LOGIN = _("Wrong username or password, or sign-in is temporarily locked.")
