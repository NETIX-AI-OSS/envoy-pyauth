"""Behavioral tests for serializer-level cross-tenant FK scoping."""

from types import SimpleNamespace
from typing import ClassVar

import django
import pytest
from django.test import override_settings
from rest_framework import serializers

django.setup()

from django.db import connection, models

from envoy_pyauth.serializers import (
    SCOPED_FK_ERROR,
    ScopedRelatedFieldsMixin,
    scoped_object_or_error,
    session_customer_filter,
)


class ScopedItem(models.Model):
    organization_id = models.IntegerField()
    is_deleted = models.BooleanField(default=False)

    class Meta:
        app_label = "envoy_serializers"


class ItemRefSerializer(ScopedRelatedFieldsMixin, serializers.Serializer):
    item = serializers.PrimaryKeyRelatedField(queryset=ScopedItem.objects.all())
    note = serializers.CharField(required=False, default="")
    scoped_related_fields: ClassVar[dict[str, str]] = {"item": "organization_id", "note": "x", "missing": "x"}


@pytest.fixture(scope="module")
def items():
    with connection.schema_editor() as editor:
        editor.create_model(ScopedItem)
    created = {
        name: ScopedItem.objects.create(organization_id=org, is_deleted=deleted)
        for name, org, deleted in [("org0", 0, False), ("org7", 7, False), ("org7_del", 7, True), ("org9", 9, False)]
    }
    yield created
    with connection.schema_editor() as editor:
        editor.delete_model(ScopedItem)


def _req(org=7, *, authenticated=True):
    return SimpleNamespace(envoy={"organization": org, "permissions": []} if authenticated else None)


@pytest.mark.parametrize(
    ("request_obj", "target", "scf", "valid"),
    [
        (_req(7), "org7", True, True),
        (_req(7), "org9", True, False),
        (_req(7), "org0", True, False),
        (_req(7), "org7_del", True, False),
        (_req(authenticated=False), "org7", True, False),
        (None, "org7", True, False),
        (_req(0), "org9", True, True),
        (_req(7), "org9", False, True),
    ],
)
def test_scoped_related_fields_mixin(items, request_obj, target, scf, valid):
    assert session_customer_filter() is True
    with override_settings(SESSION_CUSTOMER_FILTER=scf):
        assert session_customer_filter() is scf
        ser = ItemRefSerializer(data={"item": items[target].pk}, context={"request": request_obj})
        assert ser.is_valid() is valid
        if not valid:
            assert ser.errors["item"] == [SCOPED_FK_ERROR]


def test_scoped_object_or_error(items):
    assert scoped_object_or_error(_req(7), ScopedItem, None) is None
    assert scoped_object_or_error(_req(7), ScopedItem, items["org7"].pk) == items["org7"]
    for req, pk in [
        (_req(7), items["org9"].pk),
        (_req(7), items["org0"].pk),
        (_req(7), items["org7_del"].pk),
        (_req(7), 999999),
        (_req(authenticated=False), items["org7"].pk),
    ]:
        with pytest.raises(serializers.ValidationError) as exc:
            scoped_object_or_error(req, ScopedItem, pk)
        assert exc.value.detail == [SCOPED_FK_ERROR]
