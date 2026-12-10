"""Immutable public workload image references embedded by release CI."""
import json
import re
from pathlib import Path

CONTROL = Path(__file__).resolve().parents[1]
PROJECT = CONTROL / 'project' if (CONTROL / 'project').is_dir() else CONTROL.parent
CATALOG = PROJECT / 'provisioning' / 'release-images.json'


def read_images():
    if not CATALOG.exists():
        return {}
    images = json.loads(CATALOG.read_text())
    if images == {}:
        return {}
    if set(images) != {'science', 'inference'} or any(
        not isinstance(ref, str) or not re.fullmatch(r'ghcr\.io/[a-z0-9._/-]+@sha256:[a-f0-9]{64}', ref)
        for ref in images.values()
    ):
        raise ValueError('Invalid public workload image catalog in this operator release.')
    return images
