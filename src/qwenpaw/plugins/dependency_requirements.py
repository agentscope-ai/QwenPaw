# -*- coding: utf-8 -*-
"""Static package requirements shared by host and worker admission."""

from contextlib import contextmanager
from pathlib import Path
import tempfile


def normalize_package_requirements(values) -> tuple[str, ...]:
    """Use the installer's manifest syntax for capability prerequisites."""
    from .dependency_gate import manifest_requirements

    if not isinstance(values, (list, tuple)):
        raise ValueError("Dependencies must be a list of requirements")
    return tuple(
        dict.fromkeys(manifest_requirements({"dependencies": list(values)})),
    )


def validate_optional_dependencies(groups) -> None:
    """Check every declaration without inspecting an installed environment."""
    if not isinstance(groups, dict):
        raise ValueError("optional_dependencies must be an object")
    for name, values in groups.items():
        if not isinstance(name, str) or not name or name != name.strip():
            raise ValueError("Optional dependency names must be nonempty")
        normalize_package_requirements(values)


def resolve_optional_dependencies(groups, requires) -> tuple[str, ...]:
    """Resolve a capability's named requirements from its owner's manifest.

    Groups describe Python distributions, not live service providers. The
    consumer selects the execution environment and owns dependency admission.
    """
    if not isinstance(requires, (list, tuple)) or any(
        not isinstance(name, str) or not name for name in requires
    ):
        raise ValueError(
            "requires must be a list of optional dependency names",
        )
    values = []
    for name in requires:
        if name not in groups:
            raise ValueError(f"Unknown optional dependency: {name}")
        values.extend(normalize_package_requirements(groups[name]))
    return tuple(dict.fromkeys(values))


def host_requirements(manifest) -> tuple[str, ...]:
    """Select packages for declared host contributions during installation."""
    groups = manifest.registration_dependency_groups
    if (
        manifest.id == "qwenpaw-harness-codex"
        and "codex_cli" in manifest.optional_dependencies
    ):
        from .harness_migration import needs_codex_cli

        if needs_codex_cli():
            groups = (*groups, "codex_cli")
    return resolve_optional_dependencies(manifest.optional_dependencies, groups)


def harness_runtime_notice(loader, source_path):
    """Review the extracted manifest without loading the incoming plugin."""
    from packaging.requirements import Requirement

    from .dependency_gate import is_requirement_satisfied

    _, manifest = loader.read_source_manifest(source_path)
    if manifest.id == "qwenpaw-harness-claude-agent":
        # Show the proprietary CLI notice even if the SDK is already present.
        return "claude-agent"
    if manifest.id == "qwenpaw-harness-codex":
        for value in host_requirements(manifest):
            requirement = Requirement(value)
            if (
                requirement.name == "openai-codex"
                and not is_requirement_satisfied(requirement)
            ):
                return "codex"
    return None


@contextmanager
def requirements_file(requirements, path=None):
    """Adapt resolved declarations to the existing file-based installer.

    The generated file is temporary installer input, never plugin metadata.
    """
    if path is not None:
        yield path
        return
    with tempfile.TemporaryDirectory(prefix="qwenpaw-requirements-") as temp:
        target = Path(temp) / "requirements.txt"
        target.write_text("\n".join(requirements) + "\n", encoding="utf-8")
        yield target
