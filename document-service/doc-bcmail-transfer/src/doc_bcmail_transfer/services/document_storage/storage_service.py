# Copyright © 2026 Province of British Columbia
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""This class is a wrapper for document storage API calls."""
import datetime

from google.cloud import storage

from doc_bcmail_transfer.config import Config
from doc_bcmail_transfer.services.abstract_storage_service import StorageService
from doc_bcmail_transfer.services.gcp_auth.auth_service import GoogleAuthService
from doc_bcmail_transfer.services.utils.exceptions import StorageException
from doc_bcmail_transfer.utils.logging import logger

HTTP_DELETE = "delete"
HTTP_GET = "get"
HTTP_POST = "post"
CONTENT_TYPE_PDF = "application/pdf"
CONTENT_TYPE_CSV = "text/csv"


class GoogleStorageService(StorageService):  # pylint: disable=too-few-public-methods
    """Google Cloud Storage implementation.

    Maintain document storage with Google Cloud Storage API calls.
    """

    # Google cloud storage configuration.
    GCP_BUCKET_ID_BUS = None
    GCP_BUCKET_ID_BCMAIL = None

    @staticmethod
    def init_app(config: Config):
        """Set up the service"""
        GoogleStorageService.GCP_BUCKET_ID_BUS = config.GCP_CS_BUCKET_ID_BUS
        GoogleStorageService.GCP_BUCKET_ID_BCMAIL = config.GCP_CS_BUCKET_ID_BCMAIL
        logger.info(f"Buckets bus={config.GCP_CS_BUCKET_ID_BUS} bcmail={config.GCP_CS_BUCKET_ID_BCMAIL}")

    @classmethod
    def get_document(cls, name: str, doc_type: str = None):
        """Fetch the uniquely named document from cloud storage as binary data."""
        try:
            logger.info(f"Fetching doc type={doc_type}, name={name}.")
            return cls.__call_cs_api(HTTP_GET, name, None, doc_type)
        except StorageException as storage_err:
            raise storage_err
        except Exception as err:  # pylint: disable=broad-except # noqa F841;
            logger.error(f"get_document failed for doc type={doc_type}, name={name}.")
            logger.error(str(err))
            raise StorageException(f"GET document failed for doc type={doc_type}, name={name}.") from err

    @classmethod
    def get_document_link(cls, name: str, doc_type: str = None, available_days: int = 1):
        """Fetch the uniquely named document from cloud storage as a time-limited download link."""
        try:
            logger.info(f"Fetching doc type={doc_type}, name={name}.")
            return cls.__call_cs_api_link(name, None, doc_type, None, available_days)
        except StorageException as storage_err:
            raise storage_err
        except Exception as err:  # pylint: disable=broad-except # noqa F841;
            logger.error(f"get_document failed for doc type={doc_type}, name={name}.")
            logger.error(str(err))
            raise StorageException(f"GET document failed for doc type={doc_type}, name={name}.") from err

    @classmethod
    def delete_document(cls, name: str, doc_type: str = None):
        """Delete the uniquely named document from cloud storage (unit testing only)."""
        try:
            logger.info(f"Deleting doc type={doc_type}, name={name}.")
            return cls.__call_cs_api(HTTP_DELETE, name, None, doc_type)
        except Exception as err:  # pylint: disable=broad-except # noqa F841;
            logger.error(f"get_document failed for doc type {doc_type}, name {name}.")
            logger.error(str(err))
        return None

    @classmethod
    def save_document(cls, name: str, raw_data, doc_type: str = None, content_type: str = None):
        """Save or replace the named document in cloud storage with the binary data as the file contents."""
        try:
            logger.debug(f"Saving doc type={doc_type}, name={name}.")
            return cls.__call_cs_api(
                HTTP_POST, name, raw_data, doc_type, content_type if content_type else CONTENT_TYPE_PDF
            )
        except StorageException as storage_err:
            raise storage_err
        except Exception as err:  # pylint: disable=broad-except # noqa F841;
            logger.error(f"save_document failed for doc type={doc_type}, name={name}.")
            logger.error(str(err))
            raise StorageException(f"POST document failed for doc type={doc_type}, name={name}.") from err

    @classmethod
    def save_document_link(  # pylint: disable=too-many-arguments; just 1 more
        cls,
        name: str,
        raw_data,
        doc_type: str = None,
        content_type: str = None,
        available_days: int = 1,
    ):
        """Save a document to a cloud storage bucket with the binary data as the file contents. Return a link."""
        try:
            # bucket_id = cls.__get_bucket_id(doc_type)
            logger.info(f"Saving doc type={doc_type}, name={name}.")
            return cls.__call_cs_api_link(
                name, raw_data, doc_type, available_days, content_type if content_type else CONTENT_TYPE_PDF
            )
        except StorageException as storage_err:
            raise storage_err
        except Exception as err:  # pylint: disable=broad-except # noqa F841;
            logger.error(f"save_document failed for doc type={doc_type}, name={name}.")
            logger.error(str(err))
            raise StorageException(f"POST document failed for doc type={doc_type}, name={name}.") from err

    @classmethod
    def __get_bucket_id(cls, doc_type: str = None):
        """Map the document type to a bucket ID. The default is GCP_BUCKET_ID."""
        return cls.GCP_BUCKET_ID_BUS

    @classmethod
    def __call_cs_api(  # pylint: disable=too-many-arguments; just 1 more
        cls,
        method: str,
        name: str,
        data=None,
        doc_type: str = None,
        content_type: str = None,
    ):
        """Call the Cloud Storage API."""
        credentials = GoogleAuthService.get_credentials()
        storage_client = storage.Client(credentials=credentials) if credentials else storage.Client()
        bucket = storage_client.bucket(cls.__get_bucket_id(doc_type))
        blob = bucket.blob(name)
        if method == HTTP_POST:
            media_type: str = content_type if content_type else CONTENT_TYPE_PDF
            blob.upload_from_string(data=data, content_type=media_type, timeout=180.0)
            return blob.time_created
        if method == HTTP_GET:
            contents = blob.download_as_bytes()
            return contents
        if method == HTTP_DELETE:
            blob.delete()
            return None
        return None

    @classmethod
    def __call_cs_api_link(  # pylint: disable=too-many-arguments; just 1 more
        cls,
        name: str,
        data=None,
        doc_type: str = None,
        content_type: str = None,
        available_days: int = 1,
    ):
        """Call the Cloud Storage API, returning a time-limited download link."""
        credentials = GoogleAuthService.get_cs_signed_credentials()
        storage_client = storage.Client(credentials=credentials)
        bucket = storage_client.bucket(cls.__get_bucket_id(doc_type))
        blob = bucket.blob(name)
        if data:
            media_type: str = content_type if content_type else CONTENT_TYPE_PDF
            blob.upload_from_string(data=data, content_type=media_type)
        url = blob.generate_signed_url(
            version="v4",
            expiration=datetime.timedelta(days=available_days, hours=0, minutes=0),
            method="GET",
            service_account_email=credentials.service_account_email,
            access_token=credentials.token,
        )
        return url

    @classmethod
    def save_status_csv(
        cls,
        name: str,
        raw_data,
        available_days: int = 7,
    ):
        """Save a job status csv to the business bucket. Return a link."""
        try:
            logger.info(f"Saving status csv file to cloud storage, name={name}.")
            credentials = GoogleAuthService.get_cs_signed_credentials()
            storage_client = storage.Client(credentials=credentials) if credentials else storage.Client()
            bucket = storage_client.bucket(cls.GCP_BUCKET_ID_BUS)
            blob = bucket.blob(name)
            blob.upload_from_string(data=raw_data, content_type=CONTENT_TYPE_CSV)
            url = blob.generate_signed_url(
                version="v4",
                expiration=datetime.timedelta(days=available_days, hours=0, minutes=0),
                method="GET",
                service_account_email=credentials.service_account_email,
                access_token=credentials.token,
            )
            return url
        except Exception as err:  # pylint: disable=broad-except # noqa F841;
            logger.error(f"save_status_csv failed for name={name}.")
            logger.error(str(err))
            raise StorageException(f"POST save_status_csv failed for name={name}.") from err

    @classmethod
    def save_bcmail_document(cls, name: str, raw_data):
        """
        Save or replace the named document to the cloud storage BCMail bucket with the binary data as the file
        contents.
        """
        try:
            logger.debug(f"Saving BCMail file to CS name={name}.")
            credentials = GoogleAuthService.get_credentials()
            storage_client = storage.Client(credentials=credentials) if credentials else storage.Client()
            bucket = storage_client.bucket(cls.GCP_BUCKET_ID_BCMAIL)
            blob = bucket.blob(name)
            blob.upload_from_string(data=raw_data, content_type=CONTENT_TYPE_PDF)
            return blob.time_created
        except Exception as err:  # pylint: disable=broad-except # noqa F841;
            logger.error(f"save_bcmail_document failed for name={name}. {err}")
            raise StorageException(f"POST BCMail document failed for name={name}.") from err
