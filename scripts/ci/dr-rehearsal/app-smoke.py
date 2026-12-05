"""Application checks after a disaster-recovery rehearsal restore.

SYNTHETIC REHEARSAL TOOLING (scripts/ci/dr-rehearsal/run.sh, phase 10). Run
from the checkout being proved, with that checkout's environment:

    cd <rebuilt checkout> && uv run python <this file> OUT.json

Signs a seeded synthetic persona in with Django's test client (no network, no
gate password: force_login, as the test suite does) and asks the pages the
department uses first, then downloads one evidence object and compares its
bytes with the digest the database recorded. Prints and writes counts and
status codes only. Exits non-zero when a page answers otherwise than expected, no live document
version exists, or a byte differs.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.getcwd())
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django

django.setup()

from django.contrib.auth import get_user_model  # noqa: E402
from django.test import Client  # noqa: E402
from django.urls import reverse  # noqa: E402

from app.documents.models import Document, DocumentVersion  # noqa: E402
from app.matters.models import Matter  # noqa: E402

PERSONA = "sandra@example.invalid"


def main(out: Path) -> int:
    user = get_user_model().objects.get(upn=PERSONA)
    client = Client(HTTP_HOST="localhost")
    client.force_login(user)

    matter = Matter.objects.filter(deleted_at__isnull=True).order_by("pk").first()
    version = (
        DocumentVersion.objects.filter(document__in=Document.objects.visible_to(user))
        .order_by("pk")
        .first()
    )
    pages = {
        "healthz": reverse("core:healthz"),
        "home": reverse("core:home"),
        "matter_list": reverse("matters:matter_list"),
        "my_work": reverse("matters:my_work"),
        "search": reverse("search:search") + "?q=seadus",
    }
    if matter is not None:
        pages["matter_detail"] = reverse("matters:matter_detail", args=[matter.pk])
    report: dict[str, object] = {"pages": {}, "counts": {}, "download": None}
    failed = False
    # The root is a doorway: a signed-in person is redirected to Minu asjad.
    expected = {"home": 302}
    for name, url in pages.items():
        status = client.get(url).status_code
        report["pages"][name] = status  # type: ignore[index]
        failed |= status != expected.get(name, 200)

    if version is not None:
        response = client.get(reverse("documents:download", args=[version.pk]))
        body = b"".join(response.streaming_content) if response.streaming else response.content
        digest = hashlib.sha256(body).hexdigest()
        recorded = getattr(version, "sha256", None) or getattr(version, "content_sha256", None)
        same = recorded is None or digest == recorded
        report["download"] = {
            "status": response.status_code,
            "bytes": len(body),
            "sha256_matches_row": same if recorded is not None else "no digest field",
        }
        failed |= response.status_code != 200 or not same
    else:
        report["download"] = "no live document version to download"
        failed = True

    report["counts"] = {
        "matters": Matter.objects.count(),
        "matters_live": Matter.objects.filter(deleted_at__isnull=True).count(),
        "documents": Document.objects.count(),
        "document_versions": DocumentVersion.objects.count(),
        "users": get_user_model().objects.count(),
    }
    report["verdict"] = "FAIL" if failed else "PASS"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
