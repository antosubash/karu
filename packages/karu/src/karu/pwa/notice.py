"""The texts that Karu's own scripts show: ``assets/pwa-notice.js`` and ``assets/pwa-push.js``."""

from __future__ import annotations

from html import escape

from karu._internal.json import encode_client_json
from karu.i18n._translate import tr

__all__ = ["notice_script", "push_texts"]


def _texts() -> dict[str, str]:
    return {
        "waiting": tr("Saved on this device. It is sent when you are online again."),
        "expired": tr("Saved on this device. Log in again to send it."),
        "sent": tr("What you saved offline is sent."),
        "refused": tr("Something you saved offline was not accepted."),
        "failed": tr(
            "This form was not sent, and is still filled in. Check your connection and try again."
        ),
        "ended": tr(
            "You are no longer logged in, so this form was not sent. It is still filled in. "
            "Log in in a new tab and try again."
        ),
        "nothing": tr("There is no connection, so nothing was done."),
        "login": tr("Log in"),
        "show": tr("Show"),
        "reload": tr("Reload the page"),
        "dismiss": tr("Dismiss"),
        "title": tr("Saved on this device"),
        "empty": tr("Nothing is waiting."),
        "close": tr("Close"),
        "isWaiting": tr("Waiting for a connection"),
        "isRefused": tr("Not accepted"),
        "typed": tr("What you typed"),
        "correct": tr("Correct"),
        "open": tr("This was not accepted. Correct it and send it again."),
        "gone": tr("This form is not on its page any more. What you typed is still in the list."),
        "settled": tr(
            "What this corrects has been sent or deleted. Send it only if you need both."
        ),
        "logOutTitle": tr("Log out?"),
        "unsent": tr("Something you saved on this device is not sent yet. Logging out deletes it."),
        "notAll": tr("Not everything could be sent. Logging out deletes the rest."),
        "sendNow": tr("Send now"),
        "logOut": tr("Log out and delete"),
        "cancel": tr("Cancel"),
        "again": tr("Try again"),
        "delete": tr("Delete"),
        "sure": tr("Delete it for good?"),
    }


def notice_script(source: str, styles: str) -> str:
    """The tag that loads the notice, with its texts in the language of the page."""
    texts = escape(encode_client_json(_texts()).decode())
    return (
        f'<script src="{escape(source)}" data-styles="{escape(styles)}" '
        f'data-texts="{texts}" defer></script>'
    )


def push_texts() -> str:
    """What the button for push notifications says about its state, as JSON for an attribute."""
    texts = {
        "on": tr("Notifications are on for this device."),
        "off": tr("Notifications are off for this device."),
        "blocked": tr(
            "Notifications are blocked. Allow them for this site in the settings of your browser."
        ),
        "refused": tr("Notifications stay off, because they were not allowed."),
        "failed": tr("That didn't work. Check your connection and try again."),
    }
    return escape(encode_client_json(texts).decode())
