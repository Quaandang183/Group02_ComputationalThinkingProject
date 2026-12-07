import os
from pathlib import Path
os.chdir(Path(__file__).resolve().parent.parent.parent)
import glob

dup_targets = [
    "../../css/components/header.css",
    "../../css/components/bottom-bar.css",
    "../../css/components/modal.css",
    "../../css/components/loved-modal.css",
    "../../css/components/button.css"
]

for p in sorted(glob.glob("src/screens/**/*.html", recursive=True)):
    lines = open(p, encoding="utf-8").readlines()
    has_index = any("../../css/components/index.css" in l for l in lines)
    if has_index:
        new_lines = [l for l in lines if not any(dt in l for dt in dup_targets)]
        if len(new_lines) != len(lines):
            open(p, "w", encoding="utf-8").writelines(new_lines)
            print(f"Cleaned {len(lines)-len(new_lines)} duplicate component CSS links in {p}")
