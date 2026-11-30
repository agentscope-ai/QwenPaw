"""没有持久正文索引的知识条目，明确区分原件与按需解析能力。"""

from pathlib import PurePosixPath

from ..personal_library.content_extractor import SEARCHABLE_EXTENSIONS


def deferred_index_status(filename: str, size: int) -> str:
    """仅表达提取预算和格式，不能据此声称全文索引成功。"""
    if size == 0:
        return "empty"
    if size > 128 * 1024 * 1024:
        return "too_large"
    extension = PurePosixPath(filename.replace("\\", "/")).suffix.casefold().lstrip(".")
    return "on_demand" if extension in SEARCHABLE_EXTENSIONS else "unsupported"
