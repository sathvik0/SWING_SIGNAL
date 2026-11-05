"""Object storage for private call recordings and documents.

* `LocalObjectStorage` (dev/test): files on disk, served only through HMAC-signed,
  expiring URLs verified by the API.
* `S3ObjectStorage`: SSE-KMS encryption at rest, private bucket, native presigned
  GET URLs. Code-complete but NOT yet exercised against a real bucket.
"""

from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from app.core.config import get_settings
from app.core.security import sign_url_path


class ObjectStorage(ABC):
    @abstractmethod
    def put(self, key: str, data: bytes, content_type: str) -> str: ...

    @abstractmethod
    def get(self, key: str) -> bytes: ...

    @abstractmethod
    def delete(self, key: str) -> None: ...

    @abstractmethod
    def signed_url(self, key: str, ttl_seconds: int) -> str: ...


def _safe_key(key: str) -> str:
    if ".." in key.split("/") or key.startswith("/"):
        raise ValueError("invalid storage key")
    return key


class LocalObjectStorage(ObjectStorage):
    def __init__(self, root: str) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        p = (self.root / _safe_key(key)).resolve()
        if self.root not in p.parents:
            raise ValueError("invalid storage key")
        return p

    def put(self, key: str, data: bytes, content_type: str) -> str:
        p = self._path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    def get(self, key: str) -> bytes:
        return self._path(key).read_bytes()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def signed_url(self, key: str, ttl_seconds: int) -> str:
        import time

        path = f"/api/v1/files/{quote(key)}"
        exp, sig = sign_url_path(path, int(time.time()) + ttl_seconds)
        return f"{path}?exp={exp}&sig={sig}"


class S3ObjectStorage(ObjectStorage):  # pragma: no cover - requires AWS
    def __init__(self, bucket: str, region: str, endpoint_url: str | None, kms_key_id: str | None) -> None:
        import boto3

        self.bucket, self.kms_key_id = bucket, kms_key_id
        self.client = boto3.client("s3", region_name=region, endpoint_url=endpoint_url)

    def put(self, key: str, data: bytes, content_type: str) -> str:
        extra = (
            {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": self.kms_key_id}
            if self.kms_key_id
            else {"ServerSideEncryption": "AES256"}
        )
        self.client.put_object(
            Bucket=self.bucket, Key=_safe_key(key), Body=data, ContentType=content_type, **extra
        )
        return hashlib.sha256(data).hexdigest()

    def get(self, key: str) -> bytes:
        return self.client.get_object(Bucket=self.bucket, Key=_safe_key(key))["Body"].read()

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=_safe_key(key))

    def signed_url(self, key: str, ttl_seconds: int) -> str:
        return self.client.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": _safe_key(key)}, ExpiresIn=ttl_seconds
        )


@lru_cache
def get_storage() -> ObjectStorage:
    s = get_settings()
    if s.storage_backend == "s3":
        if not s.s3_bucket:
            raise RuntimeError("RCP_S3_BUCKET is required for the s3 storage backend")
        return S3ObjectStorage(s.s3_bucket, s.s3_region, s.s3_endpoint_url, s.s3_kms_key_id)
    return LocalObjectStorage(s.local_storage_path)
