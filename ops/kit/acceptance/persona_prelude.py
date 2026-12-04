# r105 acceptance prelude (KIT-03): the reader personas are resolved INSIDE the container from the database, so no name is
# typed, staged or passed on a command line. Prepended by run_in_web.sh to every acceptance script; prints primary keys only.
#   head    = the first active, real (not synthetic, not superuser) DEPARTMENT_HEAD (by pk)
#   lawyers = the two active, real SPECIALISTs with the most open Teemad (then by pk)
from django.contrib.auth import get_user_model as _r100_get_user_model
from django.db.models import Count as _R100Count
from django.db.models import Q as _R100Q

from app.accounts.models import UserRole as _R100UserRole

_R100_U = _r100_get_user_model()
_r100_real = _R100_U.objects.filter(is_active=True, is_synthetic=False, is_superuser=False)
_R100_HEAD = _r100_real.filter(role=_R100UserRole.DEPARTMENT_HEAD).order_by("pk").first()
_R100_LAWYERS = list(
    _r100_real.filter(role=_R100UserRole.SPECIALIST)
    .annotate(
        _r100_open=_R100Count("owned_matters", filter=_R100Q(owned_matters__closed_at__isnull=True))
    )
    .order_by("-_r100_open", "pk")[:2]
)
assert _R100_HEAD is not None, "no active real DEPARTMENT_HEAD"
assert len(_R100_LAWYERS) == 2, "fewer than two active real SPECIALISTs"
print(
    f"[personas] head pk={_R100_HEAD.pk}; lawyers pk={[u.pk for u in _R100_LAWYERS]} (resolved on the host; names never printed by the prelude)"
)
