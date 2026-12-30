"""In-memory S3 for the bundle bucket's kit folders (Build > From S3): get_object, copy_object, head_object."""
from __future__ import annotations

import hashlib
import io

from apps.console.api.tests.aws_shapes import shaped


@shaped("s3")
class FakeKitBucket:
    def __init__(self, objects: dict[str, bytes]):
        self.objects = dict(objects)

    def get_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise type("NoSuchKey", (Exception,), {"response": {"Error": {"Code": "NoSuchKey"}}})()
        body = self.objects[Key]
        return {"Body": io.BytesIO(body), "ETag": hashlib.md5(body).hexdigest()}

    def copy_object(self, *, Bucket, Key, CopySource, CopySourceIfMatch):
        body = self.objects[CopySource.partition("/")[2]]
        assert hashlib.md5(body).hexdigest() == CopySourceIfMatch
        self.objects[Key] = body
        return {"VersionId": "v1"}
