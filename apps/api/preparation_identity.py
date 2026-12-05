"""Code identities for the durable calculation domains.

Database revisions identify athlete inputs; these fingerprints identify the code
that interprets them. They are computed once per process from the immutable
release sources, independently of its Git SHA. Static local imports extend each
root automatically, including imports inside functions. HTTP/chat entry points
are not model dependencies. Source adapter and prepared boundary modules are
hashed without traversing their unrelated worker/authentication imports.
"""
import ast
from functools import lru_cache
from hashlib import sha256
from importlib.metadata import version as package_version
import json
from pathlib import Path
from threading import Lock


_ROOT = Path(__file__).resolve().parents[2]
_ROOTS = {
    "activity-display": ("apps.api.activity_catalog", "apps.api.activity_laps", "apps.api.hr_zone_times"),
    "activity": ("apps.api.real_service",),
    "dashboard": ("apps.api.model_service", "apps.api.planning_input_bundle",
                  "apps.api.schemas", "apps.api.read_session"),
    "learning": ("apps.api.learning_view", "apps.api.lifetime_history"),
    "pages": ("apps.api.model_service", "apps.api.speed_load", "apps.api.speed_zone_history",
              "apps.api.trainability_history", "apps.api.response_service", "apps.api.management_service",
              "apps.api.management_lifecycle", "apps.api.management_overview",
              "apps.api.management_speed_comparison", "apps.api.management_projection",
              "apps.api.method_library_service", "apps.api.energy_service", "apps.api.reserve_inbox", "apps.api.read_session"),
}
# Keep route output/validation contracts in the identity, but their unrelated
# write endpoints must not import the entire assistant into the model graph.
_CONTRACTS = {
    "activity-display": ("apps.api.routes.activities", "apps.api.activity_presentation", "apps.api.prepared_view_storage"),
    "activity": (),
    "dashboard": ("apps.api.prepared_models",),
    "learning": ("apps.api.prepared_learning",),
    "pages": ("apps.api.prepared_views", "apps.api.prepared_view_storage",
              "apps.api.routes.activities", "apps.api.routes.models", "apps.api.routes.response",
              "apps.api.routes.management", "apps.api.routes.management_speed_comparison", "apps.api.routes.energy",
              "apps.api.sync_service"),
}
# These operate on access, transport, scheduling, or telemetry. Their values
# are not scientific inputs; authorization still runs before every cache read.
_BOUNDARIES = frozenset({"apps.api.dependencies", "apps.api.planning_jobs", "apps.api.request_metrics",
    "apps.api.memory_budget", "apps.api.http_runtime", "apps.api.preparation_identity"})
_TERMINALS = frozenset({"apps.api.oauth_store", *sum(_CONTRACTS.values(), ())})


# These checked-in catalogs are read by their owning calculation modules.
_ASSETS = {
    "biathlon.method_library": ("biathlon/data/training_method_library.json",),
    "biathlon.training_methods": ("biathlon/data/methods_v08/onflows_training_method_library_v0.8.json",),
}
_identity_lock = Lock()


def _source_path(root, module):
    path = root.joinpath(*module.split(".")).with_suffix(".py")
    if path.is_file():
        return path
    path = root.joinpath(*module.split("."), "__init__.py")
    return path if path.is_file() else None


def _imports(module, path, tree):
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (item.name for item in node.names)
        elif isinstance(node, ast.ImportFrom):
            parts = package.split(".")
            prefix = ".".join(parts[:len(parts)-node.level+1]) if node.level else ""
            base = ".".join(part for part in (prefix, node.module) if part)
            yield base
            yield from (f"{base}.{item.name}" for item in node.names if item.name != "*")


# These are downstream Recovery v2 contracts, not per-recording load inputs.
# Keep shared validation and speed-test declarations in the activity identity.
_RECOVERY_DECLARATIONS = frozenset({
    "ZoneConfig", "RecoveryConfigInput", "Baseline", "RecoveryCurrentV2",
    "RecoveryDailyV2", "RecoveryForecastV2", "RecoveryMetadataV2",
    "RecoveryHistoryV2", "initial_settings",
})
_RECOVERY_ENTRYPOINTS = _RECOVERY_DECLARATIONS | {"project_recovery", "recovery_v2"}


class _UnsafeActivityProjection(Exception):
    pass


def _activity_tree(module, tree):
    """Omit only isolated downstream recovery dependencies; fail closed.

    The service itself remains fully hashed. A new call to recovery from an
    activity dependency disables the projection and restores the full graph.
    """
    if module == "apps.api.model_schemas":
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "biathlon.recovery_v2":
                if any(n.name not in {"ZONES", "defaults"} or n.asname for n in node.names):
                    raise _UnsafeActivityProjection()
        kept = [node for node in tree.body
                if getattr(node, "name", None) not in _RECOVERY_DECLARATIONS
                and not (isinstance(node, ast.ImportFrom) and node.module == "biathlon.recovery_v2")]
        references = {node.id for root in kept for node in ast.walk(root)
                      if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)}
        if references & (_RECOVERY_DECLARATIONS | {"ZONES", "defaults"}):
            raise _UnsafeActivityProjection()
        return ast.Module(body=kept, type_ignores=[]), True
    inspected = tree
    if module == "apps.api.model_service":
        # Only these existing, downstream entry points may use Recovery v2.
        # Don't exclude their bodies from the service hash: integration changes
        # remain conservative invalidations even when leaf recovery changes don't.
        from copy import deepcopy
        inspected = deepcopy(tree)
        inspected.body = [n for n in inspected.body if getattr(n, "name", None) != "project_recovery"]
        for node in inspected.body:
            if isinstance(node, ast.ClassDef) and node.name == "ModelStore":
                node.body = [n for n in node.body if getattr(n, "name", None) != "config"]
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "biathlon.recovery_v2":
                raise _UnsafeActivityProjection()
            if isinstance(node, ast.Import) and any(n.name == "biathlon.recovery_v2" for n in node.names):
                raise _UnsafeActivityProjection()
            if isinstance(node, ast.ImportFrom) and node.module == "biathlon":
                if any(n.name == "recovery_v2" and n.asname for n in node.names):
                    raise _UnsafeActivityProjection()
    for node in ast.walk(inspected):
        if isinstance(node, ast.ImportFrom) and any(
                n.name in _RECOVERY_ENTRYPOINTS and n.asname for n in node.names):
            raise _UnsafeActivityProjection()
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and (
                node.value in _RECOVERY_ENTRYPOINTS or module == "apps.api.model_service" and node.value == "config"):
            raise _UnsafeActivityProjection()
        if module == "apps.api.model_service" and isinstance(node, ast.Attribute) and node.attr == "config":
            raise _UnsafeActivityProjection()
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in _RECOVERY_ENTRYPOINTS:
            # Snapshot unions describe stored outputs; they don't calculate load.
            if module == "apps.api.schemas" and node.id == "RecoveryHistoryV2":
                continue
            raise _UnsafeActivityProjection()
        if isinstance(node, ast.Attribute) and node.attr in _RECOVERY_ENTRYPOINTS:
            raise _UnsafeActivityProjection()
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "RecoveryHistoryV2":
            raise _UnsafeActivityProjection()
    return tree, module == "apps.api.model_service"


def _source_record(root, module, *, activity=False):
    path = _source_path(root, module)
    if path is None:
        return None
    tree = ast.parse(path.read_text(encoding="utf-8"))
    omit_recovery = False
    if activity:
        tree, omit_recovery = _activity_tree(module, tree)
    dependencies = tuple(_imports(module, path, tree)) if module not in _TERMINALS else ()
    if omit_recovery:
        dependencies = tuple(name for name in dependencies if name != "biathlon.recovery_v2")
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
                if isinstance(node.body[0].value.value, str):
                    node.body = node.body[1:]
    normalized = ast.dump(tree, include_attributes=False)
    return sha256(normalized.encode()).hexdigest(), dependencies


@lru_cache(maxsize=None)
def _release_source(module, activity=False):
    # Share small digests/import lists across overlapping calculation domains.
    # ASTs and source strings are released immediately after each module.
    return _source_record(_ROOT, module, activity=activity)


def source_manifest(domain, *, root=None, _release=False, _project_activity=True):
    """Auditable source list; no imported module executes during discovery.

    Missing declared roots fail closed instead of silently accepting an old
    cache. Ordinary external library imports are covered by runtime versions.
    """
    root = root or _ROOT
    required = (*_ROOTS[domain], *_CONTRACTS[domain])
    for module in required:
        if _source_path(root, module) is None:
            raise RuntimeError(f"Missing preparation dependency: {module}")
    pending, visited, sources = list(required), set(), {}
    while pending:
        module = pending.pop()
        if module in visited or module in _BOUNDARIES:
            continue
        visited.add(module)
        activity = domain == "activity" and _project_activity
        try:
            record = (_release_source(module, activity) if _release
                      else _source_record(root, module, activity=activity))
        except _UnsafeActivityProjection:
            return source_manifest(domain, root=root, _release=_release, _project_activity=False)
        if record is None:
            continue
        sources[module], dependencies = record
        pending.extend(dependencies)
        for asset in _ASSETS.get(module, ()):
            sources[f"asset:{asset}"] = sha256(root.joinpath(asset).read_bytes()).hexdigest()
    return sources


# These exact NordicSki changes affect the current forecast and its editor.
# Historical activity calibration skips the training adjustment; the scanner
# and saved per-activity summaries have the same scientific inputs as before.
# Preserve their existing signatures across this deployment. Any subsequent
# edit to the four modules fails this match and gets a new identity normally.
_ACTIVITY_FORECAST_RELEASE = {
    "apps.api.model_service": ("ed59b0d9b9b90b77a1afb9de893b5f1fc9a6780dd0f865577d4953fe6f5f6a3d",
                               "1b5cef9ca82891a231d9cca541f14d87e1e18634a123a18b5f14b4cae617febd"),
    "apps.api.segment_reserve": ("6cb3154db593ca4d3f0809012410a655c39e12b93cbc80fbd8859bf823b14205", None),
    "apps.api.speed_candidates": ("31722b6fb4b410b4e2a22c5613067fee436fa5c53158a3bd87beb9c576551413",
                                  "99e7e1c82a332bf2433109e7fe2c6c2028523e2fff57cf12b7ec1d9427cd0888"),
    "biathlon.training_curve": ("b684d7cd9db09ceabe75d157930dd9ae78bd861e333627ce1d5bcf77c2940305",
                                "8c3f6bf4866e6d29dd2e982402269cbbdd47bc92610f93027395f7f3659bfd9a"),
}


@lru_cache(maxsize=None)
def _source_fingerprint(domain):
    # Sources and installed numerical/validation libraries are immutable for a
    # running process. Cache only their small digest, never athlete data.
    sources = source_manifest(domain, _release=True)
    if domain == "activity" and all(sources.get(m) == current for m, (current, _) in _ACTIVITY_FORECAST_RELEASE.items()):
        for module, (_, previous) in _ACTIVITY_FORECAST_RELEASE.items():
            if previous is None:
                del sources[module]
            else:
                sources[module] = previous
    identity = {"sources": sources, "runtime": {
        name: package_version(name) for name in ("numpy", "pandas", "scipy", "pydantic")}}
    return sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def source_fingerprint(domain):
    # lru_cache alone permits duplicate concurrent misses. Serialize discovery,
    # including the first HTTP request in adapters without an API lifespan.
    with _identity_lock:
        return _source_fingerprint(domain)


def warm():
    for domain in ("dashboard", "learning", "pages"):
        source_fingerprint(domain)


@lru_cache(maxsize=12)
def model_key(domain, version, *, recovery_v2):
    return sha256(json.dumps({"domain": domain, "version": version,
        "calculation": source_fingerprint(domain), "recovery_v2": recovery_v2},
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()
