"""Mail a newsletter issue to the signed-in editor, to see it before it goes out."""

from __future__ import annotations

from karu import log
from karu.auth import user
from karu.i18n import gettext as _
from karu.web import Request, Response, redirect

from karu_content.issue_mail import send_test_issue
from karu_content.newsletter import clean_address, find_issue
from karu_content.urls import address, parse_positive_int64


async def store(request: Request) -> Response:
    """Mail the issue to the signed-in editor alone."""
    issue_id = parse_positive_int64(request, "issue", _("Newsletter issue not found."))
    issue = await find_issue(issue_id)
    outcome = "studio_error"
    try:
        to = clean_address(str(getattr(user(), "email", "") or ""))
    except ValueError:
        message = _("Your account has no email address to send a test to.")
    else:
        try:
            await send_test_issue(issue, to)
        except Exception:
            log.exception("content.newsletter_test_failed", issue_id=issue.id)
            message = _("The test could not be sent. Check the mail settings.")
        else:
            outcome = "studio_notice"
            message = _("A test was sent to {email}.").format(email=to)
    request.session.flash(outcome, message)
    return redirect(address("issues.show", issue.id), status=303)
