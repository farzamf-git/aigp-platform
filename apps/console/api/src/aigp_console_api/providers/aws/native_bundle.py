"""The native Build bundle bucket (AIGP_NATIVE_BUNDLE_BUCKET): presigned PUTs for the Builder's browser, the
check that a named object version exists, and Build > From S3 reads of kit folders under kits/. boto3 is imported lazily; the client is injectable."""
from __future__ import annotations

import os

UPLOAD_SECONDS = 900


class NativeBundleStore:
    def __init__(self, *, bucket: str, region: str | None, client=None) -> None:
        self.bucket, self.region, self._client = bucket, region, client

    def _s3(self):
        if self._client is None:
            import boto3  # lazy: importing this module makes no AWS client
            from botocore.config import Config

            # The regional virtual-host endpoint: the one origin the Console's CSP connect-src allows for uploads.
            self._client = boto3.client("s3", region_name=self.region, endpoint_url=f"https://s3.{self.region}.amazonaws.com",
                                        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))
        return self._client

    def upload_url(self, key: str) -> str:
        return self._s3().generate_presigned_url("put_object", Params={"Bucket": self.bucket, "Key": key},
                                                 ExpiresIn=UPLOAD_SECONDS)

    def exists(self, key: str, version_id: str) -> bool:
        try:
            self._s3().head_object(Bucket=self.bucket, Key=key, VersionId=version_id)
        except Exception as error:
            if getattr(error, "response", {}).get("Error", {}).get("Code") in {"404", "NoSuchKey", "NoSuchVersion",
                                                                               "400"}:
                return False
            raise
        return True

    def read(self, key: str) -> tuple[bytes, str] | None:
        """The object's bytes and ETag, or None when the key is absent (kits/ grants ListBucket, so absent is 404)."""
        try:
            answer = self._s3().get_object(Bucket=self.bucket, Key=key)
        except Exception as error:
            if getattr(error, "response", {}).get("Error", {}).get("Code") in {"404", "NoSuchKey"}:
                return None
            raise
        return answer["Body"].read(), answer["ETag"]

    def copy(self, source: str, key: str, etag: str) -> str:
        """Copy the exact bytes read (CopySourceIfMatch) to ``key``; answers the new object's VersionId."""
        # The string form needs no URL encoding: kit and bundle keys are [A-Za-z0-9._/-] only.
        answer = self._s3().copy_object(Bucket=self.bucket, Key=key, CopySource=f"{self.bucket}/{source}",
                                        CopySourceIfMatch=etag)
        return answer["VersionId"]


def native_bundle_store_from_environment(environ=None) -> NativeBundleStore | None:
    environ = os.environ if environ is None else environ
    bucket = environ.get("AIGP_NATIVE_BUNDLE_BUCKET", "").strip()
    return NativeBundleStore(bucket=bucket, region=environ.get("AWS_REGION")) if bucket else None


__all__ = ["NativeBundleStore", "native_bundle_store_from_environment"]
