from typing import Any, TypeGuard, cast

from django.db.models import Q, QuerySet

from .types import EnvoyHttpRequest

#: Organization id of the platform template catalog. Platform callers act as this organization
#: to edit the shared templates; tenant callers do not read it.
TEMPLATE_ORG_ID = 0


def _organization_unresolved(organization: Any) -> bool:
    """Whether ``/auth/me/`` named no organization; a tuple, so an unhashable value compares instead of raising."""
    return organization in (None, "", "bogus")


def _is_complete_identity(identity: Any) -> TypeGuard[dict[str, Any]]:
    """The minimum trusted envelope: a dict with a resolved organization and a collection of permissions."""
    return (
        isinstance(identity, dict)
        and not _organization_unresolved(identity.get("organization"))
        and isinstance(identity.get("permissions"), (list, tuple, set, frozenset))
    )


def organization_is_isolated(request: EnvoyHttpRequest | None) -> bool:
    """Kept for compatibility: every tenant is isolated, so any resolved caller gets ``True``."""
    envoy = getattr(request, "envoy", None) if request is not None else None
    return bool(envoy)


def scoped_org_ids(request: EnvoyHttpRequest | None, include_shared: bool | None = None) -> list[int]:
    """The organization ids a tenant caller may read, its own, and only its own.

    ``include_shared=True`` adds the org-0 catalog, for the few endpoints that aggregate across
    it. It is always explicit and never derived from the request, so a tenant's scope cannot
    widen unnoticed.
    """
    envoy = cast(dict[str, Any], getattr(request, "envoy", None) or {})
    org_id = envoy["organization"]
    return [TEMPLATE_ORG_ID, org_id] if include_shared else [org_id]


class EnvoyQueryFilter:
    """Scope querysets to the caller's organization.

    A tenant caller sees only its own rows. Platform callers (``organization == 0``) get the
    unscoped global view, which is how the template catalog is edited. A caller without a
    resolved organization gets nothing.
    """

    @staticmethod
    def _identity(request: EnvoyHttpRequest | None) -> dict[str, Any] | None:
        envoy = getattr(request, "envoy", None) if request is not None else None
        if not isinstance(envoy, dict) or _organization_unresolved(envoy.get("organization")):
            return None
        return envoy

    @staticmethod
    def _unscoped(queryset: QuerySet[Any], delete_filter: bool) -> QuerySet[Any]:
        if delete_filter:
            return queryset.filter(is_deleted=False).order_by("id")
        return queryset.all()

    @classmethod
    def _scoped(
        cls,
        request: EnvoyHttpRequest | None,
        queryset: Any,
        session_customer_filter: bool,
        field_name: str,
        delete_filter: bool,
        include_shared: bool | None,
    ) -> QuerySet[Any]:
        """The one scoping rule behind both public methods; ``queryset`` may be a model manager."""
        envoy = cls._identity(request)
        if envoy is None:
            return queryset.none()
        if not session_customer_filter or str(envoy["organization"]) == str(TEMPLATE_ORG_ID):
            return cls._unscoped(queryset, delete_filter)
        org_ids = scoped_org_ids(request, include_shared)
        if delete_filter:
            return queryset.filter(Q(**{f"{field_name}__in": org_ids, "is_deleted": False})).order_by("id")
        return queryset.filter(Q(**{f"{field_name}__in": org_ids}))

    @classmethod
    def get_queryset(
        cls,
        request: EnvoyHttpRequest | None,
        model: Any,
        session_customer_filter: bool,
        field_name: str = "organization_id",
        delete_filter: bool = True,
        include_shared: bool | None = None,
    ) -> QuerySet[Any]:
        return cls._scoped(request, model.objects, session_customer_filter, field_name, delete_filter, include_shared)

    @classmethod
    def filter_queryset(
        cls,
        request: EnvoyHttpRequest | None,
        queryset: QuerySet[Any],
        session_customer_filter: bool,
        field_name: str = "organization_id",
        delete_filter: bool = True,
        include_shared: bool | None = None,
    ) -> QuerySet[Any]:
        return cls._scoped(request, queryset, session_customer_filter, field_name, delete_filter, include_shared)
