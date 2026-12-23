import sys
from pathlib import Path


if __name__ == "__main__":
    project_venv = Path(__file__).resolve().parent / ".venv"
    if Path(sys.prefix).resolve() != project_venv.resolve():
        sys.exit("请在项目根目录运行 .venv/bin/python hello.py")

    print("Hello, Python!")
