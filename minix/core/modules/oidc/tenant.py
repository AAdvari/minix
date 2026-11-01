from dataclasses import dataclass

from fastapi import HTTPException


@dataclass(frozen=True)
class Tenant:
    id: str
    name: str | None
    is_personal: bool


def _organizations(raw) -> list[tuple[str, str]]:
    """Normalise the organization claim to ``[(id, alias)]``.

    Accepts a list of aliases, a single alias string, or a Keycloak map
    ``{alias: {"id": ...}}``. Unknown shapes yield no organizations.
    """
    if isinstance(raw, str):
        return [(raw, raw)] if raw else []
    if isinstance(raw, (list, tuple)):
        return [(str(a), str(a)) for a in raw if isinstance(a, str) and a]
    if isinstance(raw, dict):
        orgs = []
        for alias, info in raw.items():
            if not isinstance(info, dict):
                continue
            org_id = info.get("id")
            orgs.append((str(org_id) if org_id else str(alias), str(alias)))
        return orgs
    return []


def resolve_tenant(claims: dict, *, claim: str, selected: str | None, sub: str) -> Tenant:
    orgs = _organizations(claims.get(claim))
    selected = selected.strip() if selected else None
    selected = selected or None

    if selected is not None:
        for org_id, alias in orgs:
            if selected in (org_id, alias):
                return Tenant(org_id, alias, False)
        raise HTTPException(status_code=403, detail={"error": "organization_not_in_token"})

    if not orgs:
        return Tenant(f"user:{sub}", None, True)
    if len(orgs) == 1:
        return Tenant(orgs[0][0], orgs[0][1], False)
    raise HTTPException(
        status_code=400,
        detail={
            "error": "organization_selection_required",
            "organizations": [org_id for org_id, _ in orgs],
        },
    )
