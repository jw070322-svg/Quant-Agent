"""Coverage identities and backup priority; never enroll or fetch a route."""
from .official import OFFICIAL

# Distinct release families are not interchangeable, even for the same publisher.
# BLS's verified official alert route can carry both families, but does not prove
# each release arrived; its parser retains the individual release_family.
COVERAGE = {
    "fed": {"monetary": ("fed-monetary",), "regulation": ("fed-bcreg",),
            "enforcement": ("fed-enforcement",)},
    "bls": {"employment": ("bls-empsit", "bls-social"),
            "inflation": ("bls-cpi", "bls-social")},
    "ecb": {"press": ("ecb-press",)},
    "statcan": {"labour": ("statcan-labour",)},
    "rba": {"media": ("rba-media",)},
    "fao": {"news": ("fao-news",)},
    "hkma": {"english": ("hkma-en",), "traditional_chinese": ("hkma-tc",)},
    "ons": {"published": ("ons-published",)},
}
STALE_AFTER = 3 * 3600  # The existing refresh gap threshold, not a publication SLA.


def prioritize_due(due, current):
    """Reorder only eligible routes, preserving deferred-first fairness."""
    backups = set()
    for groups in COVERAGE.values():
        for primary, *alternatives in groups.values():
            state = current.get(primary, {})
            if not state.get("policy_disabled") and (state.get("suspended") or state.get("status") == "failed"):
                backups.update(alternatives)
    return sorted(due, key=lambda route: (not current[route].get("last_deferred"),
                                          route not in backups))


def route_matrix(rows, now):
    """Summarize transport evidence, never infer release arrival from reachability."""
    by_id = {row["id"]: row for row in rows}
    routes = {}
    for publisher, groups in COVERAGE.items():
        for family, group in groups.items():
            for index, route_id in enumerate(group):
                row = by_id.get(route_id, {})
                status = row.get("status", "not loaded")
                last = row.get("last_valid_observation")
                observed = last is not None and 0 <= now - last <= STALE_AFTER
                freshness = "recent" if observed else "unverified" if last is None or last > now else "stale"
                availability = ("policy_disabled" if row.get("policy_disabled") else
                                "suspended" if row.get("suspended") else
                                "failed" if status == "failed" else
                                status if status in ("ok", "empty") else "unverified")
                entry = routes.setdefault(route_id, {
                    "publisher": publisher, "groups": [], "availability": availability,
                    "observation": freshness, "last_valid_observation": last,
                    "latest_publication": row.get("latest_publication"),
                    "next_retry": row.get("next_retry"),
                    "failure_site": row.get("stage"), "failure_detail": row.get("detail"),
                })
                entry["groups"].append({"family": family, "role": "primary" if index == 0 else "backup"})
    if set(routes) != set(OFFICIAL):
        raise ValueError("Coverage registry and enrolled route registry disagree.")
    publishers = {}
    for publisher, groups in COVERAGE.items():
        coverage = {}
        for family, group in groups.items():
            reachable = [route_id for route_id in group if
                         routes[route_id]["availability"] in ("ok", "empty")
                         and routes[route_id]["observation"] == "recent"]
            coverage[family] = {
                "routes": list(group), "reachable_routes": reachable,
                "route_state": ("primary_observed" if group[0] in reachable else
                                "backup_observed" if reachable else "no_recent_reachable_route"),
                "release_arrival": "unverified",  # Requires actual per-family publication evidence.
            }
        publishers[publisher] = {"coverage": coverage}
    return {"publishers": publishers, "routes": routes}
