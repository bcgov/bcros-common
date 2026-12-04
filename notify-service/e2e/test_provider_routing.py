"""E2E email provider routing rules, posted through notify-api and checked on the published topic.

GC Notify enabled: a body with any HTML tag goes to SMTP, otherwise GC Notify (Housing).
BC Notify (Housing) enabled: a body with an <img> tag or over 50,000 characters goes to SMTP,
otherwise BC Notify (Housing).
"""

from http import HTTPStatus
from unittest.mock import patch

from conftest import (
    BC_NOTIFY_HOUSING_TOPIC,
    BC_NOTIFY_TOPIC,
    GC_NOTIFY_HOUSING_TOPIC,
    GC_NOTIFY_TOPIC,
    SMTP_TOPIC,
)
import pytest

from notify_api.models import Notification, db
from notify_api.services.flags import FeatureFlag
from notify_api.services.gcp_queue import queue
from notify_api.utils.enums import Role

PROVIDER_TOPICS = {
    Notification.NotificationProvider.BC_NOTIFY: BC_NOTIFY_TOPIC,
    Notification.NotificationProvider.BC_NOTIFY_HOUSING: BC_NOTIFY_HOUSING_TOPIC,
    Notification.NotificationProvider.GC_NOTIFY: GC_NOTIFY_TOPIC,
    Notification.NotificationProvider.HOUSING: GC_NOTIFY_HOUSING_TOPIC,
    Notification.NotificationProvider.SMTP: SMTP_TOPIC,
}

EMAIL_FLAGS = (FeatureFlag.GC_NOTIFY, FeatureFlag.BC_NOTIFY, FeatureFlag.BC_NOTIFY_HOUSING)
GC_ONLY = {FeatureFlag.GC_NOTIFY: True, FeatureFlag.BC_NOTIFY: False, FeatureFlag.BC_NOTIFY_HOUSING: False}
BC_ONLY = {FeatureFlag.GC_NOTIFY: False, FeatureFlag.BC_NOTIFY: True, FeatureFlag.BC_NOTIFY_HOUSING: True}
BC_AND_GC = dict.fromkeys(EMAIL_FLAGS, True)

PLAIN = "Hello, your filing is complete."
MARKDOWN = "# Filing complete\n\n**Business:** Example Ltd.\n\n- Item one\n- [Details](https://example.com)"
SHORT_HTML = "<p>Hello, your filing is complete.</p>"
MARKDOWN_WITH_HTML = "# Filing complete\n\n<p>Your <strong>filing</strong> is complete.</p>"
MARKDOWN_HTML_IN_CODE = "# Example\n\n```html\n<p>Hello</p>\n```\n\nUse `<br>` for a line break."
IMG_HTML = '<p>Hello</p><img src="https://example.com/logo.png" alt="logo">'
MARKDOWN_WITH_IMG = '# Filing complete\n\n<img src="https://example.com/logo.png">'
MARKDOWN_IMG_IN_CODE = '# Images\n\n```html\n<img src="image.png">\n```\n\n![alt text](image.png)'
LONG_HTML = "<p>" + "x" * 50_000 + "</p>"
LONG_PLAIN = "x" * 50_001
LONG_MARKDOWN = "# Report\n\n" + "**x** " * 10_000
LIMIT_PLAIN = "x" * 50_000

SMTP = Notification.NotificationProvider.SMTP
GC = Notification.NotificationProvider.GC_NOTIFY
GC_HOUSING = Notification.NotificationProvider.HOUSING
BC = Notification.NotificationProvider.BC_NOTIFY
BC_HOUSING = Notification.NotificationProvider.BC_NOTIFY_HOUSING


@pytest.fixture
def email_flags(feature_flags):
    """Set the email provider flags for one test and restore them all to on afterwards."""

    def _set(values: dict[FeatureFlag, bool]) -> None:
        for flag, value in values.items():
            feature_flags.update(feature_flags.flag(str(flag)).variation_for_all(value))

    yield _set
    _set(dict.fromkeys(EMAIL_FLAGS, True))


def _post_email(api_app, api_client, auth_headers, body: str, request_by: str = "e2e", product: str | None = None):
    published = []
    with patch.object(
        queue,
        "publish",
        side_effect=lambda topic, payload, **_: published.append((topic, payload)),
    ):
        response = api_client.post(
            "/api/v1/notify",
            json={
                "recipients": "routing@gov.bc.ca",
                "requestBy": request_by,
                "content": {"subject": "Routing", "body": body},
            },
            headers=auth_headers(Role.SYSTEM.value, product=product),
        )

    assert response.status_code == HTTPStatus.OK, response.json
    assert response.json["notifyStatus"] == "QUEUED"
    assert len(published) == 1
    with api_app.app_context():
        provider = db.session.get(Notification, response.json["id"]).provider_code
    return provider, published[0][0]


@pytest.mark.parametrize(
    ("body", "default_expected", "housing_expected"),
    [
        pytest.param(PLAIN, GC, GC_HOUSING, id="plain"),
        pytest.param(MARKDOWN, GC, GC_HOUSING, id="markdown"),
        pytest.param(MARKDOWN_HTML_IN_CODE, GC, GC_HOUSING, id="markdown-html-in-code"),
        pytest.param(SHORT_HTML, SMTP, SMTP, id="html"),
        pytest.param(MARKDOWN_WITH_HTML, SMTP, SMTP, id="markdown-with-html"),
        pytest.param(IMG_HTML, SMTP, SMTP, id="img"),
        pytest.param(LONG_PLAIN, SMTP, SMTP, id="long-plain"),
    ],
)
def test_gc_notify_routes_any_html_to_smtp(
    api_app, api_client, auth_headers, email_flags, body, default_expected, housing_expected
):
    """GC Notify cannot render HTML, so any HTML tag goes to SMTP for both GC Notify and GC Notify Housing."""
    email_flags(GC_ONLY)

    assert _post_email(api_app, api_client, auth_headers, body) == (
        default_expected,
        PROVIDER_TOPICS[default_expected],
    )
    assert _post_email(api_app, api_client, auth_headers, body, request_by="STRR") == (
        housing_expected,
        PROVIDER_TOPICS[housing_expected],
    )


@pytest.mark.parametrize("flag_values", [BC_ONLY, BC_AND_GC], ids=["bc-only", "bc-and-gc"])
@pytest.mark.parametrize(
    ("body", "default_expected", "housing_expected"),
    [
        pytest.param(PLAIN, BC, BC_HOUSING, id="plain"),
        pytest.param(MARKDOWN, BC, BC_HOUSING, id="markdown"),
        pytest.param(SHORT_HTML, BC, BC_HOUSING, id="html"),
        pytest.param(MARKDOWN_WITH_HTML, BC, BC_HOUSING, id="markdown-with-html"),
        pytest.param(MARKDOWN_IMG_IN_CODE, BC, BC_HOUSING, id="markdown-img-in-code"),
        pytest.param(LIMIT_PLAIN, BC, BC_HOUSING, id="at-50000"),
        pytest.param(IMG_HTML, SMTP, SMTP, id="img"),
        pytest.param(MARKDOWN_WITH_IMG, SMTP, SMTP, id="markdown-with-img"),
        pytest.param(LONG_HTML, SMTP, SMTP, id="long-html"),
        pytest.param(LONG_PLAIN, SMTP, SMTP, id="long-plain"),
        pytest.param(LONG_MARKDOWN, SMTP, SMTP, id="long-markdown"),
    ],
)
def test_bc_notify_routes_img_and_long_body_to_smtp(
    api_app, api_client, auth_headers, email_flags, flag_values, body, default_expected, housing_expected
):
    """BC Notify (Housing) accepts HTML; only an <img> tag or a body over 50,000 characters goes to SMTP.

    BC Notify takes precedence over GC Notify, so the GC Notify HTML rule does not apply when both are on.
    """
    email_flags(flag_values)

    assert _post_email(api_app, api_client, auth_headers, body) == (
        default_expected,
        PROVIDER_TOPICS[default_expected],
    )
    assert _post_email(api_app, api_client, auth_headers, body, product="STRR") == (
        housing_expected,
        PROVIDER_TOPICS[housing_expected],
    )
