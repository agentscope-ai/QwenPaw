"""Extract the authorization provenance of a model-facing knowledge result."""


def knowledge_dependency(item) -> dict[str, str] | None:
    if dependency := getattr(item, "knowledge_dependency", None):
        return dependency
    document = getattr(item, "document", item)
    if getattr(document, "source_kind", None) == "uploaded":
        return None
    source = (
        getattr(document, "knowledge_source_conversation_id", None)
        or getattr(document, "source_conversation_id", None)
        or getattr(document, "conversation_id", None)
    )
    if source is not None:
        # Resolve this to the original concrete knowledge versions on registration.
        return {"source": "conversation", "version_id": str(source)}
    return None


def only_enterprise_dependencies(dependencies: tuple[dict[str, str], ...], reference_count: int) -> bool:
    return bool(dependencies) and len(dependencies) == reference_count and all(
        item["source"] == "enterprise" for item in dependencies
    )
