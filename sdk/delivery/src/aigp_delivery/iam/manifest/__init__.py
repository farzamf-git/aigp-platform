"""Canonical IAM requirement inventory and application-extension compiler."""

from aigp_delivery.iam.manifest.loader import load_packaged_iam_manifest
from aigp_delivery.iam.manifest.run_time import load_run_time_permissions, run_time_needs

__all__ = [
    "load_packaged_iam_manifest",
    "load_run_time_permissions",
    "run_time_needs",
]
