"""Comprehensive tests for NotifyService - covering core functionality and advanced scenarios."""

import base64
import unittest.mock
from unittest.mock import Mock, patch

import pytest

from notify_api.models import Notification, NotificationHistory, NotificationRequest, SmsRequest
from notify_api.models.attachment import AttachmentRequest
from notify_api.models.content import ContentRequest
from notify_api.services.flags import FeatureFlag
from notify_api.services.notify_service import SMS_CONTENT_SUBJECT, NotifyService


def bc_notify_enabled():
    """Turn on the BC Notify and BC Notify Housing feature flags."""
    enabled = {FeatureFlag.BC_NOTIFY, FeatureFlag.BC_NOTIFY_HOUSING}
    return patch(
        "notify_api.services.notify_service.flags.is_on",
        side_effect=lambda flag, default: flag in enabled or default,
    )


class TestNotifyServiceProviderSelection:
    """Test suite for provider selection logic."""

    @staticmethod
    def test_get_provider_strr_request(app):
        """STRR requests route to HOUSING when BC Notify Housing is disabled."""
        with app.app_context(), patch.dict(app.config, {"GC_NOTIFY_ENABLE": True}):
            provider = NotifyService.get_provider("STRR", "Any content")
            assert provider == Notification.NotificationProvider.HOUSING

    @staticmethod
    def test_get_provider_strr_request_lowercase(app):
        """STRR requests (lowercase) route to HOUSING when BC Notify Housing is disabled."""
        with app.app_context(), patch.dict(app.config, {"GC_NOTIFY_ENABLE": True}):
            provider = NotifyService.get_provider("strr", "Any content")
            assert provider == Notification.NotificationProvider.HOUSING

    @staticmethod
    def test_get_provider_strr_request_bc_notify_housing(app):
        """STRR requests route to BC_NOTIFY_HOUSING when BC Notify Housing is enabled."""
        with app.app_context(), bc_notify_enabled():
            provider = NotifyService.get_provider("STRR", "Any content")
            assert provider == Notification.NotificationProvider.BC_NOTIFY_HOUSING

    @staticmethod
    def test_get_provider_strr_request_lowercase_bc_notify_housing(app):
        """STRR requests (lowercase) route to BC_NOTIFY_HOUSING when BC Notify Housing is enabled."""
        with app.app_context(), bc_notify_enabled():
            provider = NotifyService.get_provider("strr", "Any content")
            assert provider == Notification.NotificationProvider.BC_NOTIFY_HOUSING

    @staticmethod
    @pytest.mark.parametrize("request_by", ["other", "", None])
    @pytest.mark.parametrize(
        ("enabled_flags", "expected"),
        [
            (
                {FeatureFlag.BC_NOTIFY, FeatureFlag.BC_NOTIFY_HOUSING},
                Notification.NotificationProvider.BC_NOTIFY_HOUSING,
            ),
            ({FeatureFlag.BC_NOTIFY, FeatureFlag.GC_NOTIFY}, Notification.NotificationProvider.HOUSING),
            ({FeatureFlag.BC_NOTIFY}, Notification.NotificationProvider.SMTP),
        ],
    )
    def test_get_provider_strr_product(
        app, request_by: str | None, enabled_flags: set[FeatureFlag], expected: str
    ) -> None:
        """The STRR product selects Housing independently of the requesting service."""
        notification_request = NotificationRequest.model_construct(
            recipients="test@example.com",
            request_by=request_by,
            content=ContentRequest(subject="Test", body="Plain text"),
        )
        notification_request._product = "STRR"
        with (
            app.app_context(),
            patch(
                "notify_api.services.notify_service.flags.is_on",
                side_effect=lambda flag, default: flag in enabled_flags,
            ),
        ):
            assert NotifyService.get_provider(request_by, "Plain text", notification_request) == expected

    @staticmethod
    @pytest.mark.parametrize("product", [None, "Business", "STRR"])
    @pytest.mark.parametrize("body", ["Plain text", '<img src="cid:logo">'])
    def test_get_provider_product_and_image_routing(app, product: str | None, body: str) -> None:
        """Only STRR selects Housing, and image content always selects SMTP."""
        notification_request = NotificationRequest.model_construct(
            recipients="test@example.com",
            request_by="other",
            content=ContentRequest(subject="Test", body=body),
        )
        notification_request._product = product
        expected = Notification.NotificationProvider.BC_NOTIFY
        if product == "STRR":
            expected = Notification.NotificationProvider.BC_NOTIFY_HOUSING
        if body.startswith("<img"):
            expected = Notification.NotificationProvider.SMTP
        with app.app_context(), bc_notify_enabled():
            assert NotifyService.get_provider("other", body, notification_request) == expected

    @staticmethod
    @pytest.mark.parametrize("request_by", ["other", "STRR"])
    @pytest.mark.parametrize(
        "body",
        ["<html><body>" + "x" * 50_000 + "</body></html>", "x" * 50_001, "# Heading\n" + "**x** " * 10_000],
    )
    def test_get_provider_body_over_limit_uses_smtp(app, request_by: str, body: str) -> None:
        """Any body over 50000 characters goes through SMTP, including STRR, plain text, and Markdown."""
        with app.app_context(), bc_notify_enabled():
            assert NotifyService.get_provider(request_by, body) == Notification.NotificationProvider.SMTP

    @staticmethod
    def test_get_provider_html_body_at_limit_uses_default_provider(app):
        """HTML at exactly 50000 characters should use the configured default provider."""
        with app.app_context(), bc_notify_enabled():
            app.config["GC_NOTIFY_ENABLE"] = True
            body = "<p>" + "x" * (50_000 - len("<p></p>")) + "</p>"
            provider = NotifyService.get_provider("other", body)
            assert provider == Notification.NotificationProvider.BC_NOTIFY

    @staticmethod
    @pytest.mark.parametrize("request_by", ["other", "STRR", "strr"])
    @pytest.mark.parametrize(
        "body",
        [
            '<html><body><img src="data:image/png;base64,AAAA"></body></html>',
            '<IMG SRC="https://example.com/logo.png">',
            '<img src="cid:logo" />',
            '<p>Backticks are literal HTML text: `<img src="logo.png">`</p>',
        ],
    )
    def test_get_provider_html_body_with_embedded_image_uses_smtp(app, request_by: str, body: str) -> None:
        """HTML image tags require SMTP for both regular and Housing requests."""
        with app.app_context(), bc_notify_enabled():
            app.config["GC_NOTIFY_ENABLE"] = True
            provider = NotifyService.get_provider(request_by, body)
            assert provider == Notification.NotificationProvider.SMTP

    @staticmethod
    @pytest.mark.parametrize("request_by", ["other", "STRR"])
    @pytest.mark.parametrize(
        "body",
        [
            '# Business information\n<img src="https://example.com/logo.png">',
            '<p>**Business information**</p><img src="cid:logo">',
        ],
    )
    def test_get_provider_markdown_with_html_image_uses_smtp(app, request_by, body):
        """Real image tags use SMTP even when the body is Markdown."""
        with app.app_context(), bc_notify_enabled():
            assert NotifyService.get_provider(request_by, body) == Notification.NotificationProvider.SMTP

    @staticmethod
    @pytest.mark.parametrize(
        "body",
        [
            '# Images\n```html\n<img src="image.png">\n```\nDone',
            '# Images\n~~~\n<img src="image.png">\n~~~',
            '**Example:** `<img src="image.png">`',
            "# Images\n![alt text](image.png)",
        ],
    )
    def test_get_provider_markdown_img_in_code_uses_bc_notify(app, body: str) -> None:
        """An <img> shown inside Markdown code, or Markdown image syntax, does not force SMTP."""
        with app.app_context(), bc_notify_enabled():
            assert NotifyService.get_provider("other", body) == Notification.NotificationProvider.BC_NOTIFY

    @staticmethod
    def test_get_provider_default_gc_notify(app):
        """Test default provider selection for plain text (GC Notify enabled, BC Notify disabled)."""
        with app.app_context():
            app.config["GC_NOTIFY_ENABLE"] = True
            provider = NotifyService.get_provider("other", "Plain text content")
            assert provider == Notification.NotificationProvider.GC_NOTIFY

    @staticmethod
    def test_get_provider_bc_notify_first_choice(app):
        """BC Notify is the first choice when the BC Notify flag is on."""
        with app.app_context(), bc_notify_enabled():
            app.config["GC_NOTIFY_ENABLE"] = True
            provider = NotifyService.get_provider("other", "Plain text content")
            assert provider == Notification.NotificationProvider.BC_NOTIFY

    @staticmethod
    def test_get_provider_gc_notify_when_bc_disabled(app):
        """GC Notify is used when BC Notify is off but GC Notify is on."""
        with app.app_context():
            app.config["GC_NOTIFY_ENABLE"] = True
            provider = NotifyService.get_provider("other", "Plain text content")
            assert provider == Notification.NotificationProvider.GC_NOTIFY

    @staticmethod
    def test_get_provider_smtp_when_both_disabled(app):
        """SMTP is used when both BC Notify and GC Notify are off."""
        with app.app_context():
            app.config["GC_NOTIFY_ENABLE"] = False
            provider = NotifyService.get_provider("other", "Plain text content")
            assert provider == Notification.NotificationProvider.SMTP

    @staticmethod
    def test_get_provider_strr_precedence_over_flags(app):
        """STRR requests route to a Housing provider, not the generic default provider."""
        with app.app_context(), bc_notify_enabled():
            app.config["GC_NOTIFY_ENABLE"] = True
            # With BC Notify enabled, STRR maps to the BC Notify Housing variant
            # rather than the plain BC_NOTIFY default.
            assert NotifyService.get_provider("STRR", "content") == Notification.NotificationProvider.BC_NOTIFY_HOUSING

    @staticmethod
    def test_get_provider_empty_content(app):
        """Test provider selection with empty content."""
        with app.app_context():
            app.config["GC_NOTIFY_ENABLE"] = True
            provider = NotifyService.get_provider("other", "")
            assert provider == Notification.NotificationProvider.GC_NOTIFY

    @staticmethod
    def test_get_provider_invalid_request_by(app):
        """Test provider selection with invalid request_by."""
        with app.app_context():
            app.config["GC_NOTIFY_ENABLE"] = True
            provider = NotifyService.get_provider("", "content")
            assert provider == Notification.NotificationProvider.GC_NOTIFY

    @staticmethod
    def test_get_provider_non_string_request_by(app):
        """Test provider selection with non-string request_by uses the default provider."""
        with app.app_context():
            app.config["GC_NOTIFY_ENABLE"] = True
            provider = NotifyService.get_provider(None, "content")
            assert provider == Notification.NotificationProvider.GC_NOTIFY

    @staticmethod
    def test_get_provider_large_attachments():
        """Test provider selection with large attachments."""

        # Create a large attachment (over 6MB)
        large_content = b"a" * (7 * 1024 * 1024)  # 7MB of data
        encoded_content = base64.b64encode(large_content).decode("utf-8")

        attachment = AttachmentRequest(file_name="large_file.pdf", file_bytes=encoded_content, attach_order="1")

        content = ContentRequest(subject="Test Subject", body="Test Body", attachments=[attachment])

        notification_request = NotificationRequest(
            recipients="+12345678901", request_by="test_service", content=content
        )

        provider = NotifyService.get_provider("test_service", "Plain text", notification_request)
        assert provider == Notification.NotificationProvider.SMTP

    @staticmethod
    def test_get_provider_small_attachments(app):
        """Test provider selection with small attachments."""

        # Create a small attachment (under 6MB)
        small_content = b"small content"
        encoded_content = base64.b64encode(small_content).decode("utf-8")

        attachment = AttachmentRequest(file_name="small_file.pdf", file_bytes=encoded_content, attach_order="1")

        content = ContentRequest(subject="Test Subject", body="Test Body", attachments=[attachment])

        notification_request = NotificationRequest(
            recipients="+12345678901", request_by="test_service", content=content
        )

        with app.app_context():
            app.config["GC_NOTIFY_ENABLE"] = True
            provider = NotifyService.get_provider("test_service", "Plain text", notification_request)
            assert provider == Notification.NotificationProvider.GC_NOTIFY

    @staticmethod
    def test_get_provider_no_attachments(app):
        """Test provider selection with no attachments."""

        content = ContentRequest(subject="Test Subject", body="Test Body")

        notification_request = NotificationRequest(
            recipients="+12345678901", request_by="test_service", content=content
        )

        with app.app_context():
            app.config["GC_NOTIFY_ENABLE"] = True
            provider = NotifyService.get_provider("test_service", "Plain text", notification_request)
            assert provider == Notification.NotificationProvider.GC_NOTIFY

    @staticmethod
    def test_get_provider_multiple_attachments_exceeding_limit():
        """Test provider selection with multiple attachments exceeding 6MB total."""

        # Create multiple attachments that together exceed 6MB
        content_4mb = b"a" * (4 * 1024 * 1024)  # 4MB
        content_3mb = b"b" * (3 * 1024 * 1024)  # 3MB (total = 7MB)

        attachment1 = AttachmentRequest(
            file_name="file1.pdf", file_bytes=base64.b64encode(content_4mb).decode("utf-8"), attach_order="1"
        )

        attachment2 = AttachmentRequest(
            file_name="file2.pdf", file_bytes=base64.b64encode(content_3mb).decode("utf-8"), attach_order="2"
        )

        content = ContentRequest(subject="Test Subject", body="Test Body", attachments=[attachment1, attachment2])

        notification_request = NotificationRequest(
            recipients="+12345678901", request_by="test_service", content=content
        )

        provider = NotifyService.get_provider("test_service", "Plain text", notification_request)
        assert provider == Notification.NotificationProvider.SMTP

    @staticmethod
    def test_get_provider_attachment_calculation_error():
        """Test provider selection when attachment size calculation fails."""

        # Mock the _calculate_attachment_size method to raise an exception
        with unittest.mock.patch.object(
            NotifyService, "_calculate_attachment_size", side_effect=Exception("Base64 decode error")
        ):
            # Create valid attachment (the mock will make it fail)
            attachment = AttachmentRequest(
                file_name="test_file.pdf",
                file_bytes="dGVzdCBjb250ZW50",  # Valid base64 for "test content"
                attach_order="1",
            )

            content = ContentRequest(subject="Test Subject", body="Test Body", attachments=[attachment])

            notification_request = NotificationRequest(
                recipients="+12345678901", request_by="test_service", content=content
            )

            # Should default to SMTP when calculation fails (safer approach)
            provider = NotifyService.get_provider("test_service", "Plain text", notification_request)
            assert provider == Notification.NotificationProvider.SMTP

    @staticmethod
    def test_contains_html_parsing_error():
        """Test HTML detection with parsing error."""
        service = NotifyService()

        with patch("notify_api.services.notify_service._HTMLTagDetector.feed", side_effect=Exception("Parse error")):
            result = service._contains_html("<invalid>html")
            assert result is False

    @staticmethod
    def test_notify_service_init():
        """Test NotifyService initialization."""
        service = NotifyService()
        assert service is not None
        assert isinstance(service, NotifyService)

    @staticmethod
    def test_create_cloud_event():
        """Test cloud event creation."""
        provider = "test_provider"
        notification_data = {"test": "data"}

        cloud_event = NotifyService._create_cloud_event(provider, notification_data)

        assert cloud_event.source == "notify-api"
        assert cloud_event.type == f"bc.registry.notify.{provider}"
        assert cloud_event.data == notification_data

    @staticmethod
    def test_update_notification_status():
        """Test notification status update."""
        mock_notification = Mock()
        provider = "test_provider"
        status = "test_status"

        NotifyService._update_notification_status(mock_notification, provider, status)

        assert mock_notification.status_code == status
        assert mock_notification.provider_code == provider
        assert mock_notification.sent_date is not None
        mock_notification.update_notification.assert_called_once()


class TestNotifyServiceQueueOperations:
    """Test suite for queue operations and notification processing."""

    @staticmethod
    def test_get_delivery_topic_gc_notify(app):
        """Test delivery topic retrieval for GC Notify provider."""
        with app.app_context():
            app.config["DELIVERY_GCNOTIFY_TOPIC"] = "test-gc-notify-topic"

            topic = NotifyService._get_delivery_topic(Notification.NotificationProvider.GC_NOTIFY)

            assert topic == "test-gc-notify-topic"

    @staticmethod
    def test_get_delivery_topic_smtp(app):
        """Test delivery topic retrieval for SMTP provider."""
        with app.app_context():
            app.config["DELIVERY_SMTP_TOPIC"] = "test-smtp-topic"

            topic = NotifyService._get_delivery_topic(Notification.NotificationProvider.SMTP)

            assert topic == "test-smtp-topic"

    @staticmethod
    def test_get_delivery_topic_housing(app):
        """Test delivery topic retrieval for Housing provider."""
        with app.app_context():
            app.config["DELIVERY_GCNOTIFY_HOUSING_TOPIC"] = "test-housing-topic"

            topic = NotifyService._get_delivery_topic(Notification.NotificationProvider.HOUSING)

            assert topic == "test-housing-topic"

    @staticmethod
    def test_get_delivery_topic_bc_notify(app):
        """Test delivery topic retrieval for BC Notify provider."""
        with app.app_context():
            app.config["DELIVERY_BC_NOTIFY_TOPIC"] = "test-bc-notify-topic"

            topic = NotifyService._get_delivery_topic(Notification.NotificationProvider.BC_NOTIFY)

            assert topic == "test-bc-notify-topic"

    @staticmethod
    def test_get_delivery_topic_bc_notify_housing(app):
        """Test delivery topic retrieval for BC Notify Housing provider."""
        with app.app_context():
            app.config["DELIVERY_BC_NOTIFY_HOUSING_TOPIC"] = "test-bc-notify-housing-topic"

            topic = NotifyService._get_delivery_topic(Notification.NotificationProvider.BC_NOTIFY_HOUSING)

            assert topic == "test-bc-notify-housing-topic"

    @staticmethod
    def test_get_delivery_topic_none_found(app):
        """Test delivery topic retrieval when no topic configured."""
        with app.app_context():
            app.config["DELIVERY_GCNOTIFY_TOPIC"] = None
            topic = NotifyService._get_delivery_topic(Notification.NotificationProvider.GC_NOTIFY)

            assert topic is None

    @staticmethod
    def test_filter_safe_recipients_production(app):
        """Test recipient filtering in production environment."""
        with app.app_context():
            app.config["DEVELOPMENT"] = False

            recipients = "test1@example.com, test2@example.com, test3@example.com"
            result = NotifyService._filter_safe_recipients(recipients)

            assert result == ["test1@example.com", "test2@example.com", "test3@example.com"]

    @staticmethod
    @patch("notify_api.services.notify_service.SafeList")
    def test_filter_safe_recipients_development_with_safe_list(mock_safe_list, app):
        """Test recipient filtering in development with safe list."""
        with app.app_context():
            app.config["DEVELOPMENT"] = True
            mock_safe_list.find_all.return_value = [
                Mock(email="test1@example.com"),
                Mock(email="test3@example.com"),
            ]

            recipients = "test1@example.com, test2@example.com, test3@example.com"
            result = NotifyService._filter_safe_recipients(recipients)

            assert result == ["test1@example.com", "test3@example.com"]

    @staticmethod
    @patch("notify_api.services.notify_service.SafeList")
    def test_filter_safe_recipients_development_no_safe_recipients(mock_safe_list, app):
        """Test recipient filtering in development with no safe recipients."""
        with app.app_context():
            app.config["DEVELOPMENT"] = True
            mock_safe_list.is_in_safe_list.return_value = False
            recipients = "test1@example.com, test2@example.com"
            result = NotifyService._filter_safe_recipients(recipients)

            assert result == []

    @staticmethod
    @pytest.mark.parametrize(
        ("provider", "filtered_recipients", "expected_recipients", "filter_called"),
        [
            (
                Notification.NotificationProvider.BC_NOTIFY,
                ["allowed@example.com"],
                ["allowed@example.com", "blocked@example.com"],
                False,
            ),
            (
                Notification.NotificationProvider.BC_NOTIFY_HOUSING,
                ["allowed@example.com"],
                ["allowed@example.com", "blocked@example.com"],
                False,
            ),
        ],
    )
    def test_queue_publish_bypasses_safe_list_for_bc_notify_providers(
        app, provider, filtered_recipients, expected_recipients, filter_called
    ):
        with app.app_context():
            request = Mock()
            request.request_by = "test-service"
            request.content.body = "Plain text"
            request.content.subject = "Test subject"
            request.recipients = "allowed@example.com, blocked@example.com"

            service = NotifyService()
            with (
                patch.object(service, "get_provider", return_value=provider),
                patch.object(
                    NotifyService, "_filter_safe_recipients", return_value=filtered_recipients
                ) as filter_recipients,
                patch.object(NotifyService, "_get_delivery_topic", return_value="test-topic"),
                patch.object(NotifyService, "_process_single_recipient", return_value=Mock()) as process_recipient,
            ):
                service.queue_publish(request)

            assert filter_recipients.called is filter_called
            assert [call.args[0] for call in process_recipient.call_args_list] == expected_recipients

    @staticmethod
    def test_queue_publish_success(app):
        """Test successful queue publishing."""
        with app.app_context():
            # Setup app config
            app.config["DEVELOPMENT"] = False
            app.config["DELIVERY_GCNOTIFY_TOPIC"] = "test-topic"

            # Create test request
            mock_request = Mock()
            mock_request.request_by = "test-service"
            mock_request.content.body = "Plain text content"
            mock_request.recipients = "test@example.com"
            mock_request.content.subject = "Test Subject"
            mock_request.model_dump_json.return_value = '{"test": "data"}'

            service = NotifyService()

            # Mock the external dependencies
            with (
                patch.object(service, "get_provider", return_value="GC_NOTIFY"),
                patch.object(service, "_filter_safe_recipients", return_value=["test@example.com"]),
                patch.object(NotifyService, "_get_delivery_topic", return_value="test-topic"),
                patch.object(
                    NotifyService,
                    "_process_single_recipient",
                    return_value=Mock(
                        recipients="test@example.com", status_code=Notification.NotificationStatus.QUEUED
                    ),
                ),
            ):
                result = service.queue_publish(mock_request)

            assert result.recipients == "test@example.com"
            assert result.status_code == Notification.NotificationStatus.QUEUED

    @staticmethod
    def test_queue_publish_no_safe_recipients(app):
        """Test queue publishing with no safe recipients."""
        with app.app_context():
            app.config["DEVELOPMENT"] = False

            mock_request = Mock()
            mock_request.request_by = "test-service"
            mock_request.content.body = "Plain text content"
            mock_request.recipients = ""  # Empty recipients

            service = NotifyService()

            # Mock to return empty list for safe recipients
            with (
                patch.object(service, "get_provider", return_value="GC_NOTIFY"),
                patch.object(NotifyService, "_filter_safe_recipients", return_value=[]),
            ):
                result = service.queue_publish(mock_request)

            assert result.recipients is None
            assert result.status_code == Notification.NotificationStatus.FAILURE

    @staticmethod
    def test_queue_publish_no_delivery_topic(app):
        """Test queue publishing with no delivery topic."""
        with app.app_context():
            app.config["DEVELOPMENT"] = False
            app.config["DELIVERY_GCNOTIFY_TOPIC"] = None  # No topic configured

            mock_request = Mock()
            mock_request.request_by = "test-service"
            mock_request.content.body = "Plain text content"
            mock_request.recipients = "test@example.com"

            service = NotifyService()

            with patch.object(service, "get_provider", return_value="GC_NOTIFY"):
                result = service.queue_publish(mock_request)

            assert result.recipients == "test@example.com"
            assert result.status_code == Notification.NotificationStatus.FAILURE

    @staticmethod
    def test_queue_publish_exception(app):
        """Test queue publishing with exception."""
        with app.app_context():
            mock_request = Mock()
            mock_request.request_by = "test-service"
            mock_request.content.body = "Plain text content"
            mock_request.recipients = "test@example.com"

            service = NotifyService()

            with patch.object(service, "get_provider", side_effect=Exception("Config error")):
                result = service.queue_publish(mock_request)

            assert result.recipients == "test@example.com"
            assert result.status_code == Notification.NotificationStatus.FAILURE

    @staticmethod
    @patch("notify_api.services.notify_service.queue")
    @patch("notify_api.services.notify_service.GcpQueue")
    @patch("notify_api.services.notify_service.Notification")
    def test_process_single_recipient_success(mock_notification_class, mock_gcp_queue, mock_queue):
        """Test successful single recipient processing."""
        # Setup mocks
        mock_notification = Mock()
        mock_notification.id = "test-notification-id"
        mock_notification_class.create_notification.return_value = mock_notification
        mock_queued_status = Mock()
        mock_queued_status.name = "QUEUED"
        mock_notification_class.NotificationStatus.QUEUED = mock_queued_status

        mock_gcp_queue.to_queue_message.return_value = "test-queue-message"
        mock_queue.publish.return_value = "test-future"

        mock_request = Mock()
        mock_request.content.subject = "Test Subject"

        notification_data = {"test": "data"}

        with (
            patch.object(NotifyService, "_create_cloud_event") as mock_create_event,
            patch.object(NotifyService, "_update_notification_status") as mock_update_status,
        ):
            mock_create_event.return_value = Mock()

            result = NotifyService._process_single_recipient(
                "test@example.com", mock_request, "GC_NOTIFY", "test-topic", notification_data
            )

        assert result == mock_notification
        mock_notification_class.create_notification.assert_called_once_with(
            mock_request, "test@example.com", "GC_NOTIFY"
        )
        mock_update_status.assert_called_once()
        # Verify cached response is set for safe access after session expiry
        assert result._cached_response["id"] == "test-notification-id"
        assert result._cached_response["recipients"] == "test@example.com"

    @staticmethod
    @patch("notify_api.services.notify_service.queue")
    @patch("notify_api.services.notify_service.Notification")
    def test_process_single_recipient_exception(mock_notification_class, mock_queue):
        """Test single recipient processing with exception."""
        mock_notification_class.create_notification.side_effect = Exception("Database error")

        mock_request = Mock()
        notification_data = {"test": "data"}

        result = NotifyService._process_single_recipient(
            "test@example.com", mock_request, "GC_NOTIFY", "test-topic", notification_data
        )

        assert result is None

    @staticmethod
    @patch("notify_api.services.notify_service.Notification")
    def test_queue_republish_no_notifications(mock_notification_class):
        """Test queue republish with no notifications found."""
        mock_notification_class.find_resend_notifications.return_value = []

        # Should not raise any exception
        NotifyService.queue_republish()

    @staticmethod
    @patch("notify_api.services.notify_service.Notification")
    def test_queue_republish_with_notifications(mock_notification_class):
        """Test queue republish with notifications found."""
        mock_notification1 = Mock()
        mock_notification1.id = "notification-1"
        mock_notification2 = Mock()
        mock_notification2.id = "notification-2"

        mock_notification_class.find_resend_notifications.return_value = [mock_notification1, mock_notification2]

        with patch.object(NotifyService, "_republish_single_notification") as mock_republish:
            mock_republish.side_effect = [True, False]  # First succeeds, second fails

            NotifyService.queue_republish()

        expected_calls = 2
        assert mock_republish.call_count == expected_calls

    @staticmethod
    @patch("notify_api.services.notify_service.Notification")
    def test_queue_republish_exception(mock_notification_class):
        """Test queue republish with exception."""
        mock_notification_class.find_resend_notifications.side_effect = Exception("Database error")

        # Should not raise any exception
        NotifyService.queue_republish()

    @staticmethod
    @patch("notify_api.services.notify_service.queue")
    @patch("notify_api.services.notify_service.GcpQueue")
    def test_republish_single_notification_success(mock_gcp_queue, mock_queue):
        """Test successful single notification republish."""
        mock_notification = Mock()
        mock_notification.id = "test-notification-id"
        mock_notification.provider_code = "GC_NOTIFY"
        mock_notification.recipients = "test@example.com"
        mock_notification.retry_count = 0

        mock_gcp_queue.to_queue_message.return_value = "test-queue-message"
        mock_queue.publish.return_value = "test-future"

        with (
            patch.object(NotifyService, "_get_delivery_topic", return_value="test-topic") as mock_get_topic,
            patch.object(NotifyService, "_create_cloud_event") as mock_create_event,
            patch.object(NotifyService, "_update_notification_status") as mock_update_status,
        ):
            mock_create_event.return_value = Mock()

            result = NotifyService._republish_single_notification(mock_notification)

        assert result is True
        mock_get_topic.assert_called_once_with("GC_NOTIFY")
        mock_update_status.assert_called_once()

    @staticmethod
    @patch("notify_api.services.notify_service.queue")
    def test_republish_single_notification_no_topic(mock_queue):
        """Test single notification republish with no delivery topic."""
        mock_notification = Mock()
        mock_notification.id = "test-notification-id"
        mock_notification.provider_code = "GC_NOTIFY"

        with patch.object(NotifyService, "_get_delivery_topic", return_value=None):
            result = NotifyService._republish_single_notification(mock_notification)

        assert result is False

    @staticmethod
    @patch("notify_api.services.notify_service.queue")
    def test_republish_single_notification_exception(mock_queue):
        """Test single notification republish with exception."""
        mock_notification = Mock()
        mock_notification.id = "test-notification-id"
        mock_notification.provider_code = "GC_NOTIFY"

        with patch.object(NotifyService, "_get_delivery_topic", side_effect=Exception("Error")):
            result = NotifyService._republish_single_notification(mock_notification)

        assert result is False

    @staticmethod
    def test_contains_html_with_various_tags():
        """Test HTML detection with various HTML tags."""
        service = NotifyService()

        # Test with different HTML structures
        assert service._contains_html("<div>content</div>") is True
        assert service._contains_html("<p>paragraph</p>") is True
        assert service._contains_html("<br>") is True
        assert service._contains_html("<span>text</span>") is True
        assert service._contains_html("plain text") is False
        assert service._contains_html("") is False
        assert service._contains_html("<invalid tag") is False
        assert service._contains_html("```csharp\nList<int> values;\n```") is False
        assert service._contains_html("# Heading\n<p>Markdown with inline HTML</p>") is False
        assert service._contains_html(" \n<p>**HTML with Markdown**</p>") is True
        assert service._contains_html("<!DOCTYPE html>") is True

    @staticmethod
    def test_filter_safe_recipients_edge_cases(app):
        """Test recipient filtering with edge cases."""
        with app.app_context():
            app.config["DEVELOPMENT"] = False

            # Test with empty recipients
            result = NotifyService._filter_safe_recipients("")
            assert result == [""]

            # Test with whitespace
            result = NotifyService._filter_safe_recipients("  test@example.com  ,  test2@example.com  ")
            assert result == ["test@example.com", "test2@example.com"]

            # Test with single recipient
            result = NotifyService._filter_safe_recipients("single@example.com")
            assert result == ["single@example.com"]

    @staticmethod
    def test_queue_publish_empty_recipient_filtering(app):
        """Test queue publish with empty recipients after filtering."""
        with app.app_context():
            app.config["DEVELOPMENT"] = False
            app.config["DELIVERY_GCNOTIFY_TOPIC"] = "test-topic"

            mock_request = Mock()
            mock_request.request_by = "test-service"
            mock_request.content.body = "Plain text content"
            mock_request.recipients = "  ,  ,  "  # Only whitespace

            service = NotifyService()

            # Mock to return empty list after filtering whitespace
            with (
                patch.object(service, "get_provider", return_value="GC_NOTIFY"),
                patch.object(service, "_filter_safe_recipients", return_value=[]),
            ):
                result = service.queue_publish(mock_request)

            assert result.status_code == Notification.NotificationStatus.FAILURE

    @staticmethod
    def test_get_provider_edge_cases(app):
        """Test provider selection with edge cases."""
        with app.app_context():
            app.config["GC_NOTIFY_ENABLE"] = True
            # Test with various request_by formats - STRR must be exact match, not substring
            assert NotifyService.get_provider("STRR", "content") == Notification.NotificationProvider.HOUSING
            assert NotifyService.get_provider("strr", "content") == Notification.NotificationProvider.HOUSING
            # These should NOT match housing since they're not exact STRR
            assert (
                NotifyService.get_provider("STRR_SOMETHING", "content") == Notification.NotificationProvider.GC_NOTIFY
            )
            assert NotifyService.get_provider("strr_test", "content") == Notification.NotificationProvider.GC_NOTIFY
            assert NotifyService.get_provider(123, "content") == Notification.NotificationProvider.GC_NOTIFY
            assert NotifyService.get_provider([], "content") == Notification.NotificationProvider.GC_NOTIFY

            # Test with HTML content edge cases
            assert (
                NotifyService.get_provider("test", "Text with angle chars but not HTML")
                == Notification.NotificationProvider.GC_NOTIFY
            )
            # Short HTML without an image does not force SMTP.
            assert NotifyService.get_provider("test", "<!-- comment -->") == Notification.NotificationProvider.GC_NOTIFY
            # GC Notify cannot render HTML, so any HTML tags force SMTP.
            assert (
                NotifyService.get_provider("test", "<script>alert('test')</script>")
                == Notification.NotificationProvider.SMTP
            )

    @staticmethod
    @pytest.mark.parametrize(
        ("request_by", "body", "expected"),
        [
            ("other", "<p>Hello</p>", Notification.NotificationProvider.SMTP),
            ("STRR", "<p>Hello</p>", Notification.NotificationProvider.SMTP),
            (None, "<p>Hello</p>", Notification.NotificationProvider.SMTP),
            ("other", "# Heading\n<p>Markdown with inline HTML</p>", Notification.NotificationProvider.GC_NOTIFY),
            ("STRR", "# Heading\n<p>Markdown with inline HTML</p>", Notification.NotificationProvider.HOUSING),
            ("other", " \n<p>**HTML with Markdown**</p>", Notification.NotificationProvider.SMTP),
            ("other", "# Heading\n`<p>` in a code span", Notification.NotificationProvider.GC_NOTIFY),
            ("STRR", "Plain text", Notification.NotificationProvider.HOUSING),
        ],
    )
    def test_get_provider_gc_notify_html_uses_smtp(app, request_by: str | None, body: str, expected: str) -> None:
        """HTML that would go to GC Notify or GC Notify Housing is sent through SMTP instead."""
        with app.app_context(), patch.dict(app.config, {"GC_NOTIFY_ENABLE": True}):
            assert NotifyService.get_provider(request_by, body) == expected

    @staticmethod
    @pytest.mark.parametrize(
        ("request_by", "expected"),
        [
            ("other", Notification.NotificationProvider.BC_NOTIFY),
            ("STRR", Notification.NotificationProvider.BC_NOTIFY_HOUSING),
        ],
    )
    def test_get_provider_bc_notify_html_unchanged(app, request_by: str, expected: str) -> None:
        """Short HTML still uses BC Notify providers when they are enabled."""
        with app.app_context(), bc_notify_enabled(), patch.dict(app.config, {"GC_NOTIFY_ENABLE": True}):
            assert NotifyService.get_provider(request_by, "<p>Hello</p>") == expected


class TestNotifyServiceSms:
    """Test suite for BC Notify SMS publishing."""

    @staticmethod
    def test_get_delivery_topic_bc_notify_sms(app):
        """BC Notify SMS uses its own delivery topic."""
        with app.app_context():
            app.config["DELIVERY_BC_NOTIFY_SMS_TOPIC"] = "test-bc-notify-sms-topic"
            topic = NotifyService._get_delivery_topic(Notification.NotificationProvider.BC_NOTIFY_SMS)
            assert topic == "test-bc-notify-sms-topic"

    @staticmethod
    def test_queue_publish_sms_queues_each_recipient_as_text(app):
        """Each SMS recipient is saved as a TEXT notification for the BC Notify SMS provider."""
        with app.app_context(), patch.dict(app.config, {"BC_NOTIFY_SMS_ENABLE": True}):
            app.config["DELIVERY_BC_NOTIFY_SMS_TOPIC"] = "test-bc-notify-sms-topic"
            sms_request = SmsRequest(recipients="2505550123, +16045550147", requestBy="test", body="Hello")
            queued = Mock(recipients="+12505550123", status_code=Notification.NotificationStatus.QUEUED)

            with patch.object(NotifyService, "_process_single_recipient", return_value=queued) as process_recipient:
                result = NotifyService().queue_publish_sms(sms_request)

            assert result is queued
            assert [call.args[0] for call in process_recipient.call_args_list] == ["+12505550123", "+16045550147"]
            notification_request = process_recipient.call_args_list[0].args[1]
            assert notification_request.notify_type == Notification.NotificationType.TEXT
            assert notification_request.content.body == "Hello"
            assert notification_request.content.subject == SMS_CONTENT_SUBJECT
            assert process_recipient.call_args_list[0].args[2] == Notification.NotificationProvider.BC_NOTIFY_SMS
            assert process_recipient.call_args_list[0].args[3] == "test-bc-notify-sms-topic"

    @staticmethod
    @pytest.mark.parametrize("request_by", ["STRR", "strr"])
    def test_queue_publish_sms_housing_uses_housing_topic(app, request_by):
        """Housing (STRR) SMS uses the BC Notify Housing SMS provider and topic."""
        with app.app_context(), patch.dict(app.config, {"BC_NOTIFY_SMS_ENABLE": True}):
            app.config["DELIVERY_BC_NOTIFY_HOUSING_SMS_TOPIC"] = "test-bc-notify-housing-sms-topic"
            sms_request = SmsRequest(recipients="+12505550123", requestBy=request_by, body="Hello")

            with patch.object(NotifyService, "_process_single_recipient", return_value=Mock()) as process_recipient:
                NotifyService().queue_publish_sms(sms_request)

            args = process_recipient.call_args.args
            assert args[2] == Notification.NotificationProvider.BC_NOTIFY_HOUSING_SMS
            assert args[3] == "test-bc-notify-housing-sms-topic"

    @staticmethod
    def test_queue_publish_sms_no_delivery_topic(app):
        """Missing SMS topic results in a FAILURE notification."""
        with app.app_context():
            app.config["DELIVERY_BC_NOTIFY_SMS_TOPIC"] = ""
            sms_request = SmsRequest(recipients="+12505550123", body="Hello")

            result = NotifyService().queue_publish_sms(sms_request)

            assert result.status_code == Notification.NotificationStatus.FAILURE

    @staticmethod
    def test_queue_publish_sms_exception(app):
        """Unexpected errors result in a FAILURE notification."""
        with app.app_context():
            sms_request = SmsRequest(recipients="+12505550123", body="Hello")

            with patch.object(NotifyService, "_queue_recipients", side_effect=Exception("boom")):
                result = NotifyService().queue_publish_sms(sms_request)

            assert result.recipients == "+12505550123"
            assert result.status_code == Notification.NotificationStatus.FAILURE


class TestNotifyServiceArchiving:
    """Tests for archiving expired/stuck notifications."""

    @staticmethod
    @patch("notify_api.services.notify_service.Notification")
    def test_archive_expired_notifications_no_notifications(mock_notification_class):
        """Test archive with no notifications found."""
        mock_notification_class.find_archivable_notifications.return_value = []

        # Should not raise any exception
        NotifyService.archive_expired_notifications()

    @staticmethod
    @patch("notify_api.services.notify_service.Notification")
    def test_archive_expired_notifications_with_notifications(mock_notification_class):
        """Test archive with notifications found - some succeed, some fail."""
        mock_notification1 = Mock()
        mock_notification1.id = "notification-1"
        mock_notification2 = Mock()
        mock_notification2.id = "notification-2"

        mock_notification_class.find_archivable_notifications.return_value = [
            mock_notification1,
            mock_notification2,
        ]

        with patch.object(NotifyService, "_archive_single_notification") as mock_archive:
            mock_archive.side_effect = [True, False]

            NotifyService.archive_expired_notifications()

        expected_calls = 2
        assert mock_archive.call_count == expected_calls

    @staticmethod
    @patch("notify_api.services.notify_service.Notification")
    def test_archive_expired_notifications_query_exception(mock_notification_class):
        """Test archive when the query itself raises."""
        mock_notification_class.find_archivable_notifications.side_effect = Exception("Database error")

        # Should not raise any exception
        NotifyService.archive_expired_notifications()

    @staticmethod
    @patch("notify_api.services.notify_service.NotificationHistory")
    @patch("notify_api.services.notify_service.db")
    def test_archive_single_notification_success(mock_db, mock_history_class):
        """Test successfully archiving a single stuck notification."""
        mock_notification = Mock()
        mock_notification.id = "test-notification-id"
        mock_notification.recipients = "test@example.com"
        mock_notification.status_code = Notification.NotificationStatus.FAILURE

        mock_history_class.create_history.return_value = Mock()

        result = NotifyService._archive_single_notification(mock_notification)

        assert result is True
        assert mock_notification.status_code == Notification.NotificationStatus.EXPIRED
        mock_history_class.create_history.assert_called_once_with(
            mock_notification, response_id=mock_notification.notify_response_id, commit=False
        )
        mock_notification.delete_notification.assert_called_once_with(commit=False)
        mock_db.session.commit.assert_called_once()

    @staticmethod
    @patch("notify_api.services.notify_service.NotificationHistory")
    @patch("notify_api.services.notify_service.db")
    def test_archive_single_notification_without_content(mock_db, mock_history_class):
        """Test archiving a legacy notification that has no content row."""
        mock_notification = Mock()
        mock_notification.id = 630969
        mock_notification.recipients = "test@example.com"
        mock_notification.status_code = Notification.NotificationStatus.FAILURE
        mock_notification.content = []

        result = NotifyService._archive_single_notification(mock_notification)

        assert result is True
        mock_history_class.create_history.assert_called_once_with(
            mock_notification,
            response_id=mock_notification.notify_response_id,
            subject=mock_history_class.MISSING_CONTENT_SUBJECT,
            commit=False,
        )
        mock_notification.delete_notification.assert_called_once_with(commit=False)
        mock_db.session.commit.assert_called_once()

    @staticmethod
    @patch("notify_api.services.notify_service.NotificationHistory")
    @patch("notify_api.services.notify_service.db")
    def test_archive_single_notification_exception(mock_db, mock_history_class):
        """Test archiving a notification when history creation raises."""
        mock_notification = Mock()
        mock_notification.id = "test-notification-id"
        mock_notification.status_code = Notification.NotificationStatus.QUEUED
        mock_notification.content = [Mock()]

        mock_history_class.create_history.side_effect = Exception("DB error")

        result = NotifyService._archive_single_notification(mock_notification)

        assert result is False
        assert mock_notification.status_code == Notification.NotificationStatus.QUEUED
        mock_db.session.rollback.assert_called_once()
        mock_notification.delete_notification.assert_not_called()

    @staticmethod
    @patch("notify_api.services.notify_service.Notification")
    def test_queue_republish_calls_archive_first(mock_notification_class):
        """Test that queue_republish archives expired notifications before resending."""
        mock_notification_class.find_resend_notifications.return_value = []

        with patch.object(NotifyService, "archive_expired_notifications") as mock_archive:
            NotifyService.queue_republish()

        mock_archive.assert_called_once()
