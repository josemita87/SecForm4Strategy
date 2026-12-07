"""Amazon S3 model store (a ``ModelStore`` and ``ModelFiles`` adapter).

Each save writes the same pair as ``LocalModelStore`` (``model.joblib`` + ``model.meta.json``)
under a folder named after the training time. Promoting a saved version points ``latest.json``
at its folder. The pair is complete before any pointer names it, so a load never pairs a new
model with old metadata, and every earlier model stays in the bucket for audit and rollback.
"""

import json
from io import BytesIO
from typing import TYPE_CHECKING, Any

import boto3
import joblib

from secform4strategy_clients.aws.errors import RETRIES, classified, read_optional
from secform4strategy_clients.store.model_store import METADATA, version_of

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

    from secform4strategy_clients.records import ModelMetadata

# The layout under the prefix: one folder per version, and the pointer to the current one
POINTER = 'latest.json'
MODEL = 'model.joblib'
METADATA_FILE = 'model.meta.json'


class S3ModelStore:
    """Save and load versioned models plus their metadata under one S3 prefix.

    Attributes:
        s3: The S3 client, retrying throttling and server errors in botocore's standard mode.
        bucket: The bucket holding the models.
        prefix: The key prefix the version folders and the pointer sit under.
    """

    def __init__(self, region: str, bucket: str, prefix: str) -> None:
        """Open an S3 client; credentials come from the environment, as for any AWS SDK.

        Args:
            region: AWS region of the bucket.
            bucket: The bucket holding the models.
            prefix: Key prefix without a trailing slash, e.g. ``models``.
        """
        self.s3: S3Client = boto3.client('s3', region_name=region, config=RETRIES)
        self.bucket = bucket
        self.prefix = prefix

    def save(self, model: object, metadata: ModelMetadata) -> str:
        """Write the model and its metadata to a new version folder, without promoting it.

        Args:
            model: The fitted model to persist.
            metadata: The facts about the model; ``trained_at`` names the version.

        Returns:
            The version.
        """
        version = version_of(metadata)
        joblib.dump(model, buffer := BytesIO())
        self._write(f'{version}/{MODEL}', buffer.getvalue())
        self._write(f'{version}/{METADATA_FILE}', METADATA.dump_json(metadata, indent=2))
        return version

    def promote(self, version: str) -> None:
        """Point ``latest.json`` at a saved version; an unsaved version is a ``PermanentError``.

        Args:
            version: The version folder, whose metadata is read and validated first.
        """
        self.metadata(version)
        self._write(POINTER, json.dumps({'version': version}).encode())

    def load(self) -> tuple[Any, ModelMetadata]:
        """Read the promoted model and its validated metadata; no promoted model is a ``PermanentError``.

        Returns:
            The model and its metadata.
        """
        version = json.loads(self._read(POINTER))['version']
        return joblib.load(BytesIO(self._read(f'{version}/{MODEL}'))), self.metadata(version)

    def latest_version(self) -> str | None:
        """Return the version ``latest.json`` names, or None when no model was promoted.

        Returns:
            The version, such as ``20261120T210617Z``.
        """
        pointer = classified('Read the model pointer', read_optional, self.s3, self.bucket, f'{self.prefix}/{POINTER}')
        return None if pointer is None else str(json.loads(pointer)['version'])

    def metadata(self, version: str) -> ModelMetadata:
        """Return a version's validated metadata, without its model.

        Args:
            version: The version folder.

        Returns:
            The metadata.
        """
        return METADATA.validate_json(self._read(f'{version}/{METADATA_FILE}'))

    def _write(self, name: str, body: bytes) -> None:
        """Write one object under the prefix."""
        classified(
            f'Write s3://{self.bucket}/{self.prefix}/{name}',
            self.s3.put_object,
            Bucket=self.bucket,
            Key=f'{self.prefix}/{name}',
            Body=body,
        )

    def _read(self, name: str) -> bytes:
        """Read one object under the prefix, its body included, so a broken download is classified too."""
        return classified(f'Read s3://{self.bucket}/{self.prefix}/{name}', self._get, f'{self.prefix}/{name}')

    def _get(self, key: str) -> bytes:
        """Download one object's body."""
        return self.s3.get_object(Bucket=self.bucket, Key=key)['Body'].read()
