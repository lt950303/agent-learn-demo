"""Read-only tools for the local demo."""

from pathlib import Path


def read_example() -> str:
    """Only expose the small hello.py example in the workspace root."""
    example = Path("hello.py")
    if example.is_symlink() or not example.is_file():
        raise OSError("找不到项目根目录中的 hello.py")
    with example.open(encoding="utf-8") as source:
        text = source.read(8193)
    if len(text) > 8192:
        raise ValueError("hello.py 超出示例大小限制")
    return text
