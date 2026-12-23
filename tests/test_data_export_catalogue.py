"""Nothing falls between the export and the list of what it leaves out (docs/adr/0268 §3).

A model added next year fails here until somebody has decided, by name, whether it
leaves and where it goes. No database.
"""

from __future__ import annotations

import re

from django.apps import apps
from django.db import models

from app.data_export import catalogue


def _labels() -> set[str]:
    return {model._meta.label for model in catalogue.all_models()}


def test_every_name_in_the_catalogue_is_a_real_model():
    named = (
        set(catalogue.LEFT_OUT)
        | set(catalogue.ONLY_FIELDS)
        | catalogue.EXPORTED
        | catalogue.LARGE_ROWS
        | {group.model_label for group in catalogue.TEEMA_GROUPS}
    )

    assert named <= _labels()


def test_every_model_has_been_decided_by_name():
    assert not catalogue.undecided_models(), (
        "New table(s). Read every column first: a token, a hash, a sign-in or network "
        "address, an address with a key in it means LEFT_OUT, with a reason. Otherwise "
        "TEEMA_GROUPS (part of what a Teema says), TABLE_ONLY or OTHER_TABLES "
        f"(app/data_export/catalogue.py): {catalogue.undecided_models()}"
    )


def test_a_model_keyed_to_a_teema_is_not_filed_as_another_table():
    keyed = {
        model._meta.label
        for model in catalogue.exported_models()
        if any(catalogue.keys_to_a_teema(model))
    }

    # `Matter.superseded_by` is a Teema's key to a Teema.
    assert keyed & catalogue.OTHER_TABLES <= {"matters.Matter"}


def test_a_model_is_in_one_place_only():
    grouped = {group.model_label for group in catalogue.TEEMA_GROUPS}

    assert not grouped & catalogue.TABLE_ONLY
    assert not grouped & catalogue.OTHER_TABLES
    assert not catalogue.TABLE_ONLY & catalogue.OTHER_TABLES
    assert not catalogue.EXPORTED & set(catalogue.LEFT_OUT)


def test_group_keys_are_unique_and_their_paths_end_at_a_teema():
    keys = [group.key for group in catalogue.TEEMA_GROUPS]
    assert len(keys) == len(set(keys))
    for group in catalogue.TEEMA_GROUPS:
        for path in group.paths:
            model = group.model
            for step in path.split("__"):
                model = model._meta.get_field(step).related_model
            assert model is apps.get_model("matters.Matter"), group


#: Column names that say «secret». Whole words, so `source_snapshot_sha256` and
#: `reference_tokens` (the numbers written on a OneNote page) are not caught by accident.
SECRET = re.compile(
    r"password|secret|credential|verifier|salt|code_digest|key_digest|token_digest|token_hash"
    r"|session_key|api_key|access_key|network|remote_addr|ip_address|user_agent|totp"
)


def test_no_exported_column_is_a_secret():
    found = [
        f"{model._meta.label}.{field.name}"
        for model in catalogue.exported_models()
        for field in catalogue.exported_fields(model)
        if SECRET.search(field.name)
    ]

    assert found == []


def test_sign_in_tables_stay_inside():
    for model in catalogue.exported_models():
        assert model._meta.app_label not in {"sessions", "auth", "admin", "mcp_access"}
        if model._meta.app_label == "accounts":
            assert model._meta.label == "accounts.User"


def test_the_account_table_leaves_as_names_and_addresses_only():
    fields = {field.name for field in catalogue.exported_fields(apps.get_model("accounts.User"))}

    assert fields == {"id", "display_name", "email", "role", "is_active", "created_at"}


def test_every_exported_column_can_be_written_as_text():
    """A `BinaryField` or a search vector would stop an export half way."""
    unwritable = [
        f"{model._meta.label}.{field.name}"
        for model in catalogue.exported_models()
        for field in catalogue.exported_fields(model)
        if isinstance(field, models.BinaryField | models.FileField)
        or field.get_internal_type() == "SearchVectorField"
    ]

    assert unwritable == []
