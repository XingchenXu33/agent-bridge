"""在临时目录验收交付样本，不覆盖原报告。"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent


def main():
    python = [sys.executable, "-B"]
    subprocess.run(python + ["-m", "unittest", "discover"], cwd=HERE, check=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "agent_bridge"
        work.mkdir()
        shutil.copy2(HERE / "agent_bridge.py", work)
        shutil.copytree(HERE / "fixtures", work / "fixtures")
        fixture = Path("fixtures/fixtures.json")
        original = (HERE / fixture).read_bytes()
        for n, seed in enumerate(("19", "19", "151"), 1):
            subprocess.run(python + ["agent_bridge.py"], cwd=work, check=True,
                           env=dict(os.environ, PYTHONHASHSEED=seed))
            if (work / fixture).read_bytes() != original:
                raise SystemExit("样本被修改")
            for name in ("report.md", "errors.log"):
                expected = (HERE / name).read_bytes()
                for folder in (HERE.parent, work, work.parent):
                    if (folder / name).read_bytes() != expected:
                        raise SystemExit(f"第 {n} 轮文件不一致，检查 {folder / name}")
            print(f"第 {n} 轮通过（哈希种子 {seed}），两处报告和日志与交付原件逐字节一致，样本未变。")


if __name__ == "__main__":
    main()
