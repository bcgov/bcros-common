# Copyright © 2022 Province of British Columbia
#
# Licensed under the Apache License, Version 2.0 (the 'License');
# you may not use this file except in compliance with the License.
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an 'AS IS' BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""This provides the service for email notify calls."""

import base64
from datetime import UTC, datetime
from html.parser import HTMLParser
import re
import uuid

from flask import current_app
from simple_cloudevent import SimpleCloudEvent
from structured_logging import StructuredLogging

from notify_api.models import (
    ContentRequest,
    Notification,
    NotificationHistory,
    NotificationRequest,
    SafeList,
    SmsRequest,
    db,
)
from notify_api.services.flags import FeatureFlag, flags
from notify_api.services.gcp_queue import GcpQueue, queue
from notify_api.utils.markdown import has_markdown_syntax

logger = StructuredLogging.get_logger()

# Constants
CLOUD_EVENT_SOURCE = "notify-api"
CLOUD_EVENT_TYPE_PREFIX = "bc.registry.notify"
STRR_REQUEST_IDENTIFIER = "STRR"
MAX_BODY_LENGTH = 50_000
# SMS has no subject, but content.subject is required for storage and history.
SMS_CONTENT_SUBJECT = "SMS"

# Feature flag and its fallback config key (used without LaunchDarkly) for each flagged provider.
PROVIDER_FLAGS: dict[str, tuple[FeatureFlag, str | None]] = {
    Notification.NotificationProvider.GC_NOTIFY: (FeatureFlag.GC_NOTIFY, "GC_NOTIFY_ENABLE"),
    Notification.NotificationProvider.HOUSING: (FeatureFlag.GC_NOTIFY, "GC_NOTIFY_ENABLE"),
    Notification.NotificationProvider.BC_NOTIFY: (FeatureFlag.BC_NOTIFY, None),
    Notification.NotificationProvider.BC_NOTIFY_HOUSING: (FeatureFlag.BC_NOTIFY_HOUSING, None),
    Notification.NotificationProvider.BC_NOTIFY_SMS: (FeatureFlag.BC_NOTIFY_SMS, "BC_NOTIFY_SMS_ENABLE"),
    Notification.NotificationProvider.BC_NOTIFY_HOUSING_SMS: (
        FeatureFlag.BC_NOTIFY_HOUSING_SMS,
        "BC_NOTIFY_SMS_ENABLE",
    ),
}

# GC Notify cannot render HTML bodies, so HTML email selected for these providers is sent via SMTP instead.
GC_NOTIFY_PROVIDERS = frozenset({
    Notification.NotificationProvider.GC_NOTIFY,
    Notification.NotificationProvider.HOUSING,
})

# Hold flags and their fallback config keys: when on, new notifications for that channel are stored as HELD
# (not published) and the resend job skips the channel; once off, the resend job releases HELD notifications.
EMAIL_HOLD_FLAG: tuple[FeatureFlag, str] = (FeatureFlag.QUEUE_EMAILS, "QUEUE_EMAILS")
SMS_HOLD_FLAG: tuple[FeatureFlag, str] = (FeatureFlag.QUEUE_SMS, "QUEUE_SMS")


class _HTMLTagDetector(HTMLParser):
    """Detect whether a body contains HTML tags."""

    def __init__(self) -> None:
        super().__init__()
        self.has_tags = False
        self.has_images = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.has_tags = True
        self.has_images = self.has_images or tag.lower() == "img"

    def handle_endtag(self, tag: str) -> None:
        self.has_tags = True

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.has_tags = True
        self.has_images = self.has_images or tag.lower() == "img"

    def handle_decl(self, decl: str) -> None:
        if re.match(r"doctype\s+html\b", decl, re.IGNORECASE):
            self.has_tags = True


class NotifyService:
    """Provides services to manages notification."""

    def __init__(self):
        """Return a Notification service instance."""

    @classmethod
    def get_provider(cls, request_by: str, content_body: str, notification_request: NotificationRequest = None) -> str:
        """Get the notify service provider based on a set of rules.

        Args:
            request_by: The service requesting the notification.
            content_body: The email body content to analyze.
            notification_request: The full notification request to check for product and attachments.

        Returns:
            The appropriate notification provider.
        """
        product = notification_request._product if notification_request else None
        if not isinstance(request_by, str):
            if product != STRR_REQUEST_IDENTIFIER:
                logger.warning(
                    f"Invalid request_by parameter type: {type(request_by)}, "
                    "checking content rules before resolving the provider"
                )
            request_by = ""

        # Rule-based provider selection. Business/technical rules take precedence;
        # otherwise the default provider is resolved from the feature flags.
        provider_rules = [
            (
                lambda: cls._body_requires_smtp(content_body),
                Notification.NotificationProvider.SMTP,
                "SMTP provider for a body over 50000 characters or containing an HTML image",
            ),
            (
                lambda: product == STRR_REQUEST_IDENTIFIER or request_by.upper() == STRR_REQUEST_IDENTIFIER,
                cls._get_housing_provider,
                "HOUSING provider for STRR request",
            ),
            (
                lambda: notification_request and cls._has_large_attachments(notification_request),
                Notification.NotificationProvider.SMTP,
                "SMTP provider for large attachments (>6MB)",
            ),
        ]

        for condition, provider, reason in provider_rules:
            try:
                if condition():
                    # A provider may be a plain enum value or a callable that resolves
                    # the provider lazily (e.g. based on feature flags).
                    resolved_provider = provider() if callable(provider) else provider
                    logger.debug(f"Using {reason}")
                    return cls._smtp_for_gc_notify_html(resolved_provider, content_body)
            except Exception as e:
                logger.error(f"Error evaluating provider rule for {reason}, defaulting to SMTP: {e}")
                return Notification.NotificationProvider.SMTP

        default_provider = cls._smtp_for_gc_notify_html(cls._get_default_provider(), content_body)
        logger.debug(f"Using default provider: {default_provider}")
        return default_provider

    @classmethod
    def _smtp_for_gc_notify_html(cls, provider: str, content_body: str | None) -> str:
        """Return SMTP instead of a GC Notify provider when the body is classified as HTML."""
        if provider in GC_NOTIFY_PROVIDERS and content_body and cls._contains_html(content_body):
            logger.debug(f"Using SMTP provider for HTML content instead of {provider}")
            return Notification.NotificationProvider.SMTP
        return provider

    @classmethod
    def _body_requires_smtp(cls, body: str | None) -> bool:
        """Apply the length and image constraints to new emails and resends."""
        return bool(body and (len(body) > MAX_BODY_LENGTH or cls._contains_html_image(body)))

    @classmethod
    def _get_housing_provider(cls) -> str:
        """Resolve the Housing email provider from feature flags.

        Selection order:
            1. BC Notify Housing - when ``enable-bc-notify-housing`` is on.
            2. GC Notify Housing - when ``enable-gc-notify`` is on.
            3. SMTP - when both flags are off.

        Returns:
            The Housing notification provider.
        """
        if cls._is_provider_enabled(Notification.NotificationProvider.BC_NOTIFY_HOUSING):
            return Notification.NotificationProvider.BC_NOTIFY_HOUSING
        if cls._is_provider_enabled(Notification.NotificationProvider.HOUSING):
            return Notification.NotificationProvider.HOUSING
        return Notification.NotificationProvider.SMTP

    @classmethod
    def _get_default_provider(cls) -> str:
        """Resolve the default email provider from feature flags.

        Selection order:
            1. BC Notify - when ``enable-bc-notify`` is on.
            2. GC Notify - when ``enable-gc-notify`` is on.
            3. SMTP - when both flags are off.

        Returns:
            The default notification provider.
        """
        if cls._is_provider_enabled(Notification.NotificationProvider.BC_NOTIFY):
            return Notification.NotificationProvider.BC_NOTIFY
        if cls._is_provider_enabled(Notification.NotificationProvider.GC_NOTIFY):
            return Notification.NotificationProvider.GC_NOTIFY
        return Notification.NotificationProvider.SMTP

    @staticmethod
    def _is_enabled(flag: FeatureFlag, config_key: str | None = None) -> bool:
        """Evaluate a LaunchDarkly flag, defaulting to the app config value (or off when no key is given)."""
        default = bool(current_app.config.get(config_key)) if config_key else False
        return flags.is_on(flag, default)

    @classmethod
    def _is_provider_enabled(cls, provider: str) -> bool:
        """Return whether the provider's feature flag is on; providers without a flag (SMTP) are always on."""
        flag_config = PROVIDER_FLAGS.get(provider)
        if not flag_config:
            return True
        return cls._is_enabled(*flag_config)

    @classmethod
    def _is_held(cls, provider: str | None) -> bool:
        """Return whether the channel (SMS or email) of the provider is currently held."""
        is_sms = provider in Notification.SMS_PROVIDERS
        return cls._is_enabled(*(SMS_HOLD_FLAG if is_sms else EMAIL_HOLD_FLAG))

    @classmethod
    def _resolve_resend_provider(cls, provider: str) -> str | None:
        """Return the provider to resend with, re-routing email away from a provider whose flag is now off.

        Returns None when the provider is disabled and has no fallback (SMS).
        """
        if cls._is_provider_enabled(provider):
            return provider
        if provider in {Notification.NotificationProvider.BC_NOTIFY, Notification.NotificationProvider.GC_NOTIFY}:
            return cls._get_default_provider()
        if provider in {Notification.NotificationProvider.BC_NOTIFY_HOUSING, Notification.NotificationProvider.HOUSING}:
            return cls._get_housing_provider()
        return None

    @staticmethod
    def _scan_html(content: str) -> _HTMLTagDetector:
        """Parse HTML tags, ignoring code examples only when the body is Markdown."""
        if has_markdown_syntax(content):
            content = re.sub(r"(?ms)^\s{0,3}(```|~~~).*?(^\s{0,3}\1|\Z)", "", content)
            content = re.sub(r"(`+)[^`]*?\1", "", content)
        html_detector = _HTMLTagDetector()
        html_detector.feed(content)
        return html_detector

    @classmethod
    def _contains_html(cls, content: str) -> bool:
        """Classify HTML bodies, giving leading HTML priority over Markdown syntax."""
        try:
            if has_markdown_syntax(content):
                return False
            return cls._scan_html(content).has_tags
        except Exception as err:
            logger.warning(f"Error parsing content for HTML: {err}")
            return False

    @classmethod
    def _contains_html_image(cls, content: str) -> bool:
        """Check whether content contains an image element."""
        try:
            return cls._scan_html(content).has_images
        except Exception as err:
            logger.warning(f"Error parsing content for HTML images: {err}")
            return False

    @classmethod
    def _has_large_attachments(cls, notification_request: NotificationRequest) -> bool:
        """Check if the total size of attachments exceeds 6MB.

        Args:
            notification_request: The notification request to check

        Returns:
            True if total attachment size > 6MB, False otherwise
        """
        if not notification_request.content or not notification_request.content.attachments:
            return False

        total_size = 0
        max_size = 6 * 1024 * 1024  # 6MB in bytes

        try:
            for attachment in notification_request.content.attachments:
                attachment_size = cls._calculate_attachment_size(attachment)
                total_size += attachment_size

                # Early exit if we exceed the limit
                if total_size > max_size:
                    logger.debug(f"Total attachment size ({total_size} bytes) exceeds 6MB limit")
                    return True

            logger.debug(f"Total attachment size: {total_size} bytes (within 6MB limit)")
            return False

        except Exception as err:
            logger.warning(f"Error calculating attachment sizes: {err}")
            # Default to SMTP if we can't calculate size (safer approach)
            return True

    @classmethod
    def _calculate_attachment_size(cls, attachment) -> int:
        """Calculate the size of a single attachment.

        Args:
            attachment: The attachment request object

        Returns:
            Size in bytes

        Raises:
            Exception: If attachment size cannot be determined
        """
        if attachment.file_bytes:
            # For base64 encoded content, decode and get length
            decoded_bytes = base64.b64decode(attachment.file_bytes)
            return len(decoded_bytes)
        if attachment.file_url:
            # For file URLs, we would need to download to get exact size
            # For now, we'll estimate based on typical file sizes or return 0
            # This could be enhanced to make a HEAD request to get Content-Length
            logger.debug(f"Cannot determine exact size for file URL: {attachment.file_url}")
            return 0
        return 0

    @staticmethod
    def _get_delivery_topic(provider: str) -> str | None:
        """Get the appropriate delivery topic for the given provider.

        Args:
            provider: The notification provider

        Returns:
            The delivery topic configuration key or None if not found
        """
        topic_mapping = {
            Notification.NotificationProvider.GC_NOTIFY: current_app.config.get("DELIVERY_GCNOTIFY_TOPIC"),
            Notification.NotificationProvider.SMTP: current_app.config.get("DELIVERY_SMTP_TOPIC"),
            Notification.NotificationProvider.HOUSING: current_app.config.get("DELIVERY_GCNOTIFY_HOUSING_TOPIC"),
            Notification.NotificationProvider.BC_NOTIFY: current_app.config.get("DELIVERY_BC_NOTIFY_TOPIC"),
            Notification.NotificationProvider.BC_NOTIFY_HOUSING: current_app.config.get(
                "DELIVERY_BC_NOTIFY_HOUSING_TOPIC"
            ),
            Notification.NotificationProvider.BC_NOTIFY_SMS: current_app.config.get("DELIVERY_BC_NOTIFY_SMS_TOPIC"),
            Notification.NotificationProvider.BC_NOTIFY_HOUSING_SMS: current_app.config.get(
                "DELIVERY_BC_NOTIFY_HOUSING_SMS_TOPIC"
            ),
        }

        topic = topic_mapping.get(provider)
        if not topic:
            logger.error(f"No delivery topic configured for provider: {provider}")

        return topic

    @staticmethod
    def _filter_safe_recipients(recipients: str) -> list[str]:
        """Filter recipients based on the safe list in the development environment.

        Args:
            recipients: A comma-separated string of recipient email addresses.

        Returns:
            A list of safe-listed recipients.
        """
        recipient_list = [r.strip() for r in recipients.split(",")]

        if not current_app.config.get("DEVELOPMENT"):
            return recipient_list

        safe_list_emails = {safe.email.lower() for safe in SafeList.find_all()}

        safe_recipients = [r for r in recipient_list if r.lower() in safe_list_emails]

        unsafe_recipients = [r for r in recipient_list if r.lower() not in safe_list_emails]

        if unsafe_recipients:
            logger.info(f"Recipients not in safe list and were filtered out: {unsafe_recipients}")

        return safe_recipients

    @staticmethod
    def _create_cloud_event(provider: str, notification_data: dict) -> SimpleCloudEvent:
        """Create a cloud event for the notification.

        Args:
            provider: The notification provider
            notification_data: The notification data

        Returns:
            A configured SimpleCloudEvent
        """
        return SimpleCloudEvent(
            id=str(uuid.uuid4()),
            source=CLOUD_EVENT_SOURCE,
            subject=None,
            time=datetime.now(tz=UTC).isoformat(),
            type=f"{CLOUD_EVENT_TYPE_PREFIX}.{provider}",
            data=notification_data,
        )

    @staticmethod
    def _update_notification_status(notification: Notification, provider: str, status: str) -> None:
        """Update notification status and metadata.

        Args:
            notification: The notification to update
            provider: The provider code
            status: The status to set
        """
        notification.status_code = status
        if provider:
            notification.provider_code = provider
        notification.sent_date = datetime.now(UTC)
        notification.update_notification()

    def queue_publish(self, notification_request: NotificationRequest) -> Notification:
        """Send the notification to the appropriate queue.

        Args:
            notification_request: The notification request to process

        Returns:
            A Notification object with the processing result
        """
        try:
            provider = self.get_provider(
                notification_request.request_by,
                notification_request.content.body,
                notification_request,
            )

            # Filter recipients based on safe list in development
            # BC Notify bypasses safe-list filtering; other providers still use it.
            if provider in {
                Notification.NotificationProvider.BC_NOTIFY,
                Notification.NotificationProvider.BC_NOTIFY_HOUSING,
            }:
                safe_recipients = [
                    recipient.strip() for recipient in notification_request.recipients.split(",") if recipient.strip()
                ]
            else:
                safe_recipients = NotifyService._filter_safe_recipients(notification_request.recipients)

            if not safe_recipients:
                logger.warning("No valid recipients after safe list filtering")
                notification = Notification()
                notification.recipients = None
                notification.status_code = Notification.NotificationStatus.FAILURE
                return notification

            return NotifyService._queue_recipients(notification_request, provider, safe_recipients)

        except Exception as err:
            logger.error(f"Unexpected error in queue_publish: {err}")
            notification = Notification()
            notification.recipients = notification_request.recipients
            notification.status_code = Notification.NotificationStatus.FAILURE
            return notification

    def queue_publish_sms(self, sms_request: SmsRequest) -> Notification:
        """Save the SMS notification and send it to the BC Notify (or Housing) SMS queue.

        Args:
            sms_request: The SMS request to process

        Returns:
            A Notification object with the processing result
        """
        try:
            notification_request = NotificationRequest(
                recipients=sms_request.recipients,
                request_by=sms_request.request_by,
                notify_type=Notification.NotificationType.TEXT,
                content=ContentRequest(subject=SMS_CONTENT_SUBJECT, body=sms_request.body),
            )
            notification_request._product = getattr(sms_request, "_product", None)
            recipients = [recipient.strip() for recipient in sms_request.recipients.split(",") if recipient.strip()]
            if (sms_request.request_by or "").upper() == STRR_REQUEST_IDENTIFIER:
                provider = Notification.NotificationProvider.BC_NOTIFY_HOUSING_SMS
            else:
                provider = Notification.NotificationProvider.BC_NOTIFY_SMS

            if not NotifyService._is_provider_enabled(provider):
                logger.warning(f"SMS provider {provider} is disabled by feature flag {PROVIDER_FLAGS[provider][0]}")
                notification = Notification()
                notification.recipients = sms_request.recipients
                notification.status_code = Notification.NotificationStatus.FAILURE
                return notification

            return NotifyService._queue_recipients(notification_request, provider, recipients)

        except Exception as err:
            logger.error(f"Unexpected error in queue_publish_sms: {err}")
            notification = Notification()
            notification.recipients = sms_request.recipients
            notification.status_code = Notification.NotificationStatus.FAILURE
            return notification

    @staticmethod
    def _queue_recipients(
        notification_request: NotificationRequest, provider: str, safe_recipients: list[str]
    ) -> Notification:
        """Create a notification per recipient and publish each to the provider's delivery topic.

        When the provider's channel is held (queue-emails / queue-sms flag), notifications are stored as
        HELD and not published; the resend job publishes them once the hold is lifted.
        """
        delivery_topic = NotifyService._get_delivery_topic(provider)
        if not delivery_topic:
            logger.error(f"No delivery topic configured for provider: {provider}")
            notification = Notification()
            notification.recipients = notification_request.recipients
            notification.status_code = Notification.NotificationStatus.FAILURE
            return notification

        held = NotifyService._is_held(provider)
        if held:
            logger.info(f"Holding notifications for provider {provider}: the hold feature flag is on")

        # Only include notificationId; the delivery service will fetch the full
        # notification from the database. Including the full request (with large
        # attachments) in the Pub/Sub message would exceed the 10MB size limit.
        notification_data = {
            "notificationId": None,
        }

        successful_notifications = []

        for recipient in safe_recipients:
            clean_recipient = recipient.strip()
            if not clean_recipient:
                continue

            notification = NotifyService._process_single_recipient(
                clean_recipient, notification_request, provider, delivery_topic, notification_data, held=held
            )
            if notification:
                successful_notifications.append(notification)
            else:
                logger.error(f"Failed to process notification for recipient: {clean_recipient}")
                notification = Notification()
                notification.recipients = clean_recipient
                notification.status_code = Notification.NotificationStatus.FAILURE
                return notification

        logger.info(
            f"Successfully {'held' if held else 'queued'} notifications for {len(successful_notifications)} recipients"
        )

        # If multiple recipients were handled, they are all queued, but API returns one object structure
        if successful_notifications:
            return successful_notifications[0]

        notification = Notification()
        notification.recipients = ",".join(safe_recipients)
        notification.status_code = (
            Notification.NotificationStatus.HELD if held else Notification.NotificationStatus.QUEUED
        )
        return notification

    @staticmethod
    def _process_single_recipient(  # noqa: PLR0913 - held is a keyword-only switch
        recipient: str,
        notification_request: NotificationRequest,
        provider: str,
        delivery_topic: str,
        notification_data: dict,
        *,
        held: bool = False,
    ) -> Notification | None:
        """Process notification for a single recipient.

        Args:
            recipient: The recipient email address
            notification_request: The notification request
            provider: The notification provider
            delivery_topic: The delivery topic
            notification_data: The notification data template
            held: Store the notification as HELD without publishing it

        Returns:
            The created Notification object if successful, None otherwise
        """
        try:
            # Create notification record
            notification = Notification.create_notification(notification_request, recipient, provider)

            # Capture notification ID while attributes are fresh (before any
            # commit expires them).  Store a cached response dict so the API
            # endpoint can return it even if the row is later deleted or the
            # session state is expired/detached.
            cached_id = notification.id
            notification_data["notificationId"] = cached_id

            if held:
                status = Notification.NotificationStatus.HELD
                logger.info(f"Held notification ID {cached_id} for {recipient} - not published")
            else:
                status = Notification.NotificationStatus.QUEUED
                cloud_event = NotifyService._create_cloud_event(provider, notification_data)
                publish_future = queue.publish(delivery_topic, GcpQueue.to_queue_message(cloud_event))

                logger.info(
                    f"Queued notification for {recipient} - Subject: {notification_request.content.subject} - "
                    f"Future: {publish_future}"
                )

            NotifyService._update_notification_status(notification, provider, status)

            # Attach a cached response so the caller can safely build a JSON
            # reply without touching SQLAlchemy-managed attributes (which may
            # be expired or belong to a deleted row by now).
            notification._cached_response = {
                "id": cached_id,
                "recipients": recipient,
                "product": notification.product,
                "notifyStatus": status.name,
            }

            return notification

        except Exception as err:
            logger.error(f"Error processing notification for {recipient}: {err}")

            # Try to update notification status to failure if notification was created
            try:
                if "notification" in locals():
                    NotifyService._update_notification_status(
                        notification, provider, Notification.NotificationStatus.FAILURE
                    )
            except Exception as update_err:
                logger.error(f"Failed to update notification status for {recipient}: {update_err}")

            return None

    @staticmethod
    def queue_republish() -> None:
        """Republish notifications to queue.

        This method archives any notifications that have been stuck for too
        long (see archive_expired_notifications), then finds the remaining
        notifications that need to be resent (including HELD ones) and
        republishes them to the appropriate queue based on their provider.

        A channel whose hold flag (queue-emails / queue-sms) is on is skipped;
        when both are on, the job does nothing.
        """
        hold_email = NotifyService._is_enabled(*EMAIL_HOLD_FLAG)
        hold_sms = NotifyService._is_enabled(*SMS_HOLD_FLAG)
        if hold_email and hold_sms:
            logger.info("Email and SMS are held by feature flags - skipping resend job")
            return
        if hold_email or hold_sms:
            logger.info(
                f"{'Email' if hold_email else 'SMS'} is held by feature flag - resending the other channel only"
            )

        NotifyService.archive_expired_notifications()

        try:
            notifications = Notification.find_resend_notifications(
                include_email=not hold_email, include_sms=not hold_sms
            )

            if not notifications:
                logger.info("No notifications found for republishing")
                return

            logger.info(f"Found {len(notifications)} notifications to republish")

            successful_count = 0
            failed_count = 0

            for notification in notifications:
                if NotifyService._republish_single_notification(notification):
                    successful_count += 1
                else:
                    failed_count += 1

            logger.info(f"Republish completed - Success: {successful_count}, Failed: {failed_count}")

        except Exception as err:
            logger.error(f"Error in queue_republish: {err}")

    @staticmethod
    def _republish_single_notification(notification: Notification) -> bool:
        """Republish a single notification.

        Args:
            notification: The notification to republish

        Returns:
            True if successful, False otherwise
        """
        try:
            provider = NotifyService._resolve_resend_provider(notification.provider_code)
            if provider and provider not in Notification.SMS_PROVIDERS:
                contents = notification.content if isinstance(notification.content, list) else []
                body = contents[0].body if contents else None
                provider = (
                    Notification.NotificationProvider.SMTP
                    if NotifyService._body_requires_smtp(body)
                    else NotifyService._smtp_for_gc_notify_html(provider, body)
                )
            if not provider:
                logger.warning(
                    f"Provider {notification.provider_code} is disabled by feature flag - "
                    f"not republishing notification ID: {notification.id}"
                )
                return False
            if provider != notification.provider_code:
                logger.info(
                    f"Re-routing notification ID {notification.id} from provider "
                    f"{notification.provider_code} to {provider}"
                )

            delivery_topic = NotifyService._get_delivery_topic(provider)
            if not delivery_topic:
                logger.error(f"No delivery topic for provider {provider}, notification ID: {notification.id}")
                return False

            # Prepare republish data
            republish_data = {
                "notificationId": notification.id,
            }

            # Create and publish cloud event
            cloud_event = NotifyService._create_cloud_event(provider, republish_data)
            publish_future = queue.publish(delivery_topic, GcpQueue.to_queue_message(cloud_event))

            logger.info(
                f"Republished notification ID {notification.id} for {notification.recipients} - "
                f"Future: {publish_future}"
            )

            # Update notification status and bump retry count
            notification.retry_count = (notification.retry_count or 0) + 1
            NotifyService._update_notification_status(notification, provider, Notification.NotificationStatus.QUEUED)

            if notification.retry_count >= Notification.RESEND_MAX_RETRY_COUNT:
                logger.warning(
                    f"Notification ID {notification.id} reached max retry count "
                    f"({Notification.RESEND_MAX_RETRY_COUNT}) - will no longer be auto-resent"
                )

            return True

        except Exception as err:
            logger.error(f"Error republishing notification ID {notification.id}: {err}")
            return False

    @staticmethod
    def archive_expired_notifications() -> None:
        """Archive notifications that have been stuck for too long.

        Notifications that have not reached a clean terminal state within
        Notification.ARCHIVE_AFTER_DAYS (e.g. still QUEUED/FAILURE/PENDING, or
        a SENT row whose post-delivery cleanup never completed) are moved to
        notification_history with status EXPIRED and removed from the active
        notification table, so they stop being resent and stop inflating the
        working set.
        """
        try:
            notifications = Notification.find_archivable_notifications()

            if not notifications:
                logger.info("No notifications found for archiving")
                return

            logger.info(f"Found {len(notifications)} notifications to archive as expired")

            archived_count = 0
            failed_count = 0

            for notification in notifications:
                if NotifyService._archive_single_notification(notification):
                    archived_count += 1
                else:
                    failed_count += 1

            logger.info(f"Archive completed - Archived: {archived_count}, Failed: {failed_count}")

        except Exception as err:
            logger.error(f"Error in archive_expired_notifications: {err}")

    @staticmethod
    def _archive_single_notification(notification: Notification) -> bool:
        """Archive a single stale notification as EXPIRED.

        Writes the history row and deletes the notification/content within a
        single DB transaction, so a mid-process failure can't leave the
        notification stranded in an EXPIRED state without a corresponding
        history record (or vice versa) - see the analogous fix in
        notify-delivery's send_notification for the same class of bug.

        Args:
            notification: The notification to archive

        Returns:
            True if successful, False otherwise
        """
        original_status = notification.status_code

        try:
            notification.status_code = Notification.NotificationStatus.EXPIRED

            if notification.content:
                NotificationHistory.create_history(
                    notification, response_id=notification.notify_response_id, commit=False
                )
            else:
                logger.warning(
                    f"Archiving notification ID {notification.id} without content; using a placeholder history subject"
                )
                NotificationHistory.create_history(
                    notification,
                    response_id=notification.notify_response_id,
                    subject=NotificationHistory.MISSING_CONTENT_SUBJECT,
                    commit=False,
                )

            notification.delete_notification(commit=False)

            db.session.commit()

            logger.info(
                f"Archived notification ID {notification.id} for {notification.recipients} as EXPIRED "
                f"(was {original_status})"
            )

            return True

        except Exception as err:
            db.session.rollback()
            notification.status_code = original_status
            logger.error(f"Error archiving notification ID {notification.id}: {err}")
            return False
