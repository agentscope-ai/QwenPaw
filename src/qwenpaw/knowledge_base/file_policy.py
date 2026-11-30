"""知识文档展示及入库规则；历史图片原件的读取授权保持独立。"""

import re
from pathlib import Path

IMAGE_EXTENSIONS = frozenset({
    "png", "jpg", "jpeg", "jfif", "gif", "webp", "svg", "bmp", "ico",
    "tif", "tiff", "avif", "heic", "heif", "apng", "jxl",
})
FILE_TYPE_EXTENSIONS = {
    "pdf": frozenset({"pdf"}),
    "word": frozenset({"doc", "docx", "docm", "dot", "dotx", "dotm", "odt", "ott", "rtf"}),
    "presentation": frozenset({"ppt", "pptx", "pptm", "pot", "potx", "potm", "pps", "ppsx", "ppsm", "odp", "otp"}),
    "spreadsheet": frozenset({"xls", "xlsx", "xlsm", "xlt", "xltx", "xltm", "ods", "ots", "csv", "tsv"}),
    "text": frozenset({"md", "mdx", "markdown", "txt", "json", "jsonl", "ndjson", "yaml", "yml", "toml", "xml", "html", "htm", "log", "rst", "ini", "cfg", "conf", "adoc", "asciidoc", "sql"}),
}
IMAGE_UPLOAD_MESSAGE = "知识库仅保存文档，暂不接收图片。图片仍可在对话中上传和查看。"


def is_image_document(name: str, media_type: str | None = None) -> bool:
    return (
        (media_type or "").split(";", 1)[0].strip().casefold().startswith("image/")
        or Path(name).suffix.casefold().lstrip(".") in IMAGE_EXTENSIONS
    )


def _extension_pattern(extensions) -> str:
    return r"\.(" + "|".join(sorted(extensions)) + ")$"


def document_visibility_sql(name_column: str, media_column: str) -> str:
    """字段表达式只由代码提供，不接受请求中的字符串。"""
    for column in (name_column, media_column):
        if not re.fullmatch(r"[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*", column):
            raise ValueError("invalid_document_column")
    return (
        f"lower(coalesce({media_column},'')) NOT LIKE 'image/%' "
        f"AND lower({name_column}) !~ '{_extension_pattern(IMAGE_EXTENSIONS)}'"
    )


def document_type_sql(file_type: str, name_column: str = "d.name") -> str:
    if file_type == "other":
        extensions = frozenset().union(*FILE_TYPE_EXTENSIONS.values())
        return f"lower({name_column}) !~ '{_extension_pattern(extensions)}'"
    if file_type not in FILE_TYPE_EXTENSIONS:
        raise ValueError("invalid_file_type")
    return f"lower({name_column}) ~ '{_extension_pattern(FILE_TYPE_EXTENSIONS[file_type])}'"
