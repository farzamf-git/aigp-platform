"""Optional integrations with Gateway, Registry, and Observability."""

from importlib import import_module

_OPTIONAL_EXPORTS = {
    "gateway_inference_definition": "aigp.control_plane.routing.integrations.gateway.definitions",
    "model_target_manifest": "aigp.control_plane.routing.integrations.registry",
    "registry_records_for_target": "aigp.control_plane.routing.integrations.registry",
    "route_targets_from_config": "aigp.control_plane.routing.integrations.gateway.definitions",
    "split_versioned_ref": "aigp.control_plane.routing.integrations.gateway.definitions",
}


def __getattr__(name: str):
    """Load an optional integration only when a consumer requests it."""

    module_name = _OPTIONAL_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(name)
    value = getattr(import_module(module_name), name)
    globals()[name] = value
    return value


