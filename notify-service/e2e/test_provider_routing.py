"""E2E email provider routing rules, posted through notify-api and checked on the published topic.

Long bodies and actual HTML images always use SMTP. Otherwise HTML uses SMTP for GC
Notify, while Markdown and text use the enabled provider. Leading HTML takes precedence
over Markdown syntax when determining BC Notify's bodyType.
"""

import base64
from http import HTTPStatus
from unittest.mock import patch

from conftest import (
    BC_NOTIFY_API_KEY,
    BC_NOTIFY_HOUSING_API_KEY,
    BC_NOTIFY_HOUSING_TOPIC,
    BC_NOTIFY_TOPIC,
    GC_NOTIFY_HOUSING_TOPIC,
    GC_NOTIFY_TOPIC,
    SMTP_TOPIC,
)
from notify_delivery.services.providers.bc_notify import BCNotify
import pytest

from notify_api.models import Notification, db
from notify_api.services.flags import FeatureFlag
from notify_api.services.gcp_queue import queue
from notify_api.services.notify_service import NotifyService
from notify_api.utils.enums import Role
from notify_api.utils.markdown import has_markdown_syntax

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
HTML_WITH_MARKDOWN = "<p>**Filing complete**</p>\n- Business information"
DOCTYPE_HTML = " \n<!DOCTYPE html><html><body>**Filing complete**</body></html>"
MARKDOWN_WITH_HTML = "# Filing complete\n\n<p>Your <strong>filing</strong> is complete.</p>"
MARKDOWN_HTML_IN_CODE = "# Example\n\n```html\n<p>Hello</p>\n```\n\nUse `<br>` for a line break."
IMG_HTML = '<p>Hello</p><img src="https://example.com/logo.png" alt="logo">'
HTML_IMAGE_IN_BACKTICKS = '<p>Backticks are literal HTML text: `<img src="logo.png">`</p>'
MARKDOWN_WITH_IMG = '# Filing complete\n\n<img src="https://example.com/logo.png">'
MARKDOWN_IMG_IN_CODE = '# Images\n\n```html\n<img src="image.png">\n```\n\n![alt text](image.png)'
MARKDOWN_WITH_INLINE_IMAGES = (
    'Here is an inline icon <img src="https://example.com" alt="icon" width="20"> '
    "inside a **bold** sentence.\n\n"
    '- **Item One:** <img src="https://example.com" alt="thumb" width="50"> '
    "Bullet point with a thumbnail.\n"
    "- **Item Two:** Another bullet point with *italics*.\n\n"
    "> A Markdown blockquote containing an image:\n"
    '> <img src="https://example.com" alt="quote image" width="200">'
)
MARKDOWN_IMG_AT_LIMIT = MARKDOWN_WITH_IMG + "x" * (50_000 - len(MARKDOWN_WITH_IMG))
LONG_HTML = "<p>" + "x" * 50_000 + "</p>"
LONG_PLAIN = "x" * 50_001
LONG_MARKDOWN = "# Report\n\n" + "**x** " * 10_000
LONG_MARKDOWN_WITH_IMG = MARKDOWN_IMG_AT_LIMIT + "x"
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


def _post_email(
    api_app, api_client, auth_headers, body: str, request_by: str | None = "e2e", product: str | None = None
):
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
        pytest.param(MARKDOWN_WITH_HTML, GC, GC_HOUSING, id="markdown-with-html"),
        pytest.param(HTML_WITH_MARKDOWN, SMTP, SMTP, id="html-with-markdown"),
        pytest.param(DOCTYPE_HTML, SMTP, SMTP, id="doctype-html"),
        pytest.param(MARKDOWN_WITH_INLINE_IMAGES, SMTP, SMTP, id="markdown-with-images"),
        pytest.param(IMG_HTML, SMTP, SMTP, id="img"),
        pytest.param(HTML_IMAGE_IN_BACKTICKS, SMTP, SMTP, id="html-image-in-backticks"),
        pytest.param(LIMIT_PLAIN, GC, GC_HOUSING, id="at-50000"),
        pytest.param(LONG_PLAIN, SMTP, SMTP, id="long-plain"),
    ],
)
def test_gc_notify_routes_by_body_format(
    api_app, api_client, auth_headers, email_flags, body, default_expected, housing_expected
):
    """HTML uses SMTP; Markdown-starting mixed content without images can use GC Notify."""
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
        pytest.param(HTML_WITH_MARKDOWN, BC, BC_HOUSING, id="html-with-markdown"),
        pytest.param(DOCTYPE_HTML, BC, BC_HOUSING, id="doctype-html"),
        pytest.param(MARKDOWN_WITH_HTML, BC, BC_HOUSING, id="markdown-with-html"),
        pytest.param(MARKDOWN_IMG_IN_CODE, BC, BC_HOUSING, id="markdown-img-in-code"),
        pytest.param(MARKDOWN_WITH_IMG, SMTP, SMTP, id="markdown-with-img"),
        pytest.param(MARKDOWN_WITH_INLINE_IMAGES, SMTP, SMTP, id="markdown-with-inline-images"),
        pytest.param('<p>**bold**</p><img src="cid:logo">', SMTP, SMTP, id="html-with-markdown-image"),
        pytest.param(MARKDOWN_IMG_AT_LIMIT, SMTP, SMTP, id="markdown-img-at-50000"),
        pytest.param(LIMIT_PLAIN, BC, BC_HOUSING, id="at-50000"),
        pytest.param(IMG_HTML, SMTP, SMTP, id="img"),
        pytest.param(HTML_IMAGE_IN_BACKTICKS, SMTP, SMTP, id="html-image-in-backticks"),
        pytest.param(LONG_HTML, SMTP, SMTP, id="long-html"),
        pytest.param(LONG_PLAIN, SMTP, SMTP, id="long-plain"),
        pytest.param(LONG_MARKDOWN, SMTP, SMTP, id="long-markdown"),
        pytest.param(LONG_MARKDOWN_WITH_IMG, SMTP, SMTP, id="long-markdown-with-img"),
    ],
)
def test_bc_notify_routes_img_and_long_body_to_smtp(
    api_app, api_client, auth_headers, email_flags, flag_values, body, default_expected, housing_expected
):
    """Any actual HTML image or body over 50,000 characters goes to SMTP.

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


@pytest.mark.parametrize(
    ("body", "product", "expected"),
    [
        pytest.param(MARKDOWN_WITH_HTML, None, BC, id="markdown"),
        pytest.param(MARKDOWN_WITH_HTML, "STRR", BC_HOUSING, id="housing-markdown"),
        pytest.param(MARKDOWN_WITH_INLINE_IMAGES, "STRR", SMTP, id="housing-markdown-image"),
        pytest.param(IMG_HTML, None, SMTP, id="html-image"),
        pytest.param(LONG_MARKDOWN_WITH_IMG, None, SMTP, id="long-markdown"),
    ],
)
def test_missing_requester_still_applies_content_rules(
    api_app, api_client, auth_headers, email_flags, body, product, expected
):
    """A null optional requester does not bypass image or size rules."""
    email_flags(BC_AND_GC)
    assert _post_email(api_app, api_client, auth_headers, body, request_by=None, product=product) == (
        expected,
        PROVIDER_TOPICS[expected],
    )


@pytest.mark.parametrize(
    ("body", "expected_type"),
    [
        (PLAIN, "text"),
        (SHORT_HTML, "html"),
        (HTML_WITH_MARKDOWN, "html"),
        (DOCTYPE_HTML, "html"),
        (MARKDOWN_WITH_HTML, "markdown"),
        ('**bold** <img src="image.png">', "markdown"),
        ("[link](https://example.com) <span>text</span>", "markdown"),
        ("```html\n<p>Example</p>\n```\n", "markdown"),
    ],
)
def test_routing_and_delivery_agree_on_body_format(body, expected_type):
    """Separate builds must apply the same body classification."""
    assert has_markdown_syntax(body) is (expected_type == "markdown")
    assert NotifyService._contains_html(body) is (expected_type == "html")
    assert BCNotify._determine_body_type(body) == expected_type


@pytest.mark.parametrize(
    ("product", "provider", "topic", "endpoint", "api_key"),
    [
        (None, BC, BC_NOTIFY_TOPIC, "/bcnotify/", BC_NOTIFY_API_KEY),
        ("STRR", BC_HOUSING, BC_NOTIFY_HOUSING_TOPIC, "/bcnotify-housing/", BC_NOTIFY_HOUSING_API_KEY),
    ],
)
@pytest.mark.parametrize(
    ("body", "expected_type", "expected_body"),
    [
        pytest.param(PLAIN, "text", PLAIN, id="text"),
        pytest.param(SHORT_HTML, "html", SHORT_HTML, id="html"),
        pytest.param(HTML_WITH_MARKDOWN, "html", HTML_WITH_MARKDOWN, id="html-with-markdown"),
        pytest.param(DOCTYPE_HTML, "html", DOCTYPE_HTML, id="doctype-html"),
        pytest.param(MARKDOWN_WITH_HTML, "markdown", MARKDOWN_WITH_HTML, id="markdown-with-html"),
        pytest.param(
            "Here is <span style='font-size: 24px;'>large text</span> in a **bold** sentence.",
            "markdown",
            "Here is <span style='font-size: 24px;'>large text</span> in a **bold** sentence.",
            id="markdown-prose-font-size",
        ),
        pytest.param(
            "**Update**\n<span style='font-size: 24px;'>Large text</span>",
            "markdown",
            "**Update**  \n<span style='font-size: 24px;'>Large text</span>",
            id="markdown-font-size",
        ),
    ],
)
def test_bc_notify_detects_body_format(
    api_app,
    api_client,
    delivery_client,
    auth_headers,
    email_flags,
    product,
    provider,
    topic,
    endpoint,
    api_key,
    body,
    expected_type,
    expected_body,
):
    """The chosen worker sends the detected format and only changes Markdown line breaks."""
    email_flags(BC_AND_GC)
    published = []
    with patch.object(queue, "publish", side_effect=lambda topic, payload, **_: published.append((topic, payload))):
        response = api_client.post(
            "/api/v1/notify",
            json={
                "recipients": "routing@gov.bc.ca",
                "requestBy": "e2e",
                "content": {"subject": "Routing", "body": body},
            },
            headers=auth_headers(Role.SYSTEM.value, product=product),
        )

    assert response.status_code == HTTPStatus.OK
    assert response.json["notifyProvider"] == provider.name
    assert response.json["notifyStatus"] == "QUEUED"
    assert len(published) == 1
    assert published[0][0] == topic

    envelope = {
        "subscription": "projects/e2e/subscriptions/test",
        "message": {"data": base64.b64encode(published[0][1]).decode()},
    }
    with patch("notify_delivery.services.providers.bc_notify.requests.post") as provider_post:
        provider_post.return_value.json.return_value = {"notifyId": "bc-response-id"}
        push = delivery_client.post(endpoint, json=envelope)

    assert push.status_code == HTTPStatus.OK
    provider_post.assert_called_once()
    request = provider_post.call_args.kwargs
    assert request["headers"]["X-API-KEY"] == api_key
    content = request["json"]["content"]
    assert content["bodyType"] == expected_type
    assert content["body"] == expected_body
    with api_app.app_context():
        notification = db.session.get(Notification, response.json["id"])
        assert notification.provider_code == provider
        assert notification.status_code == Notification.NotificationStatus.SENT
