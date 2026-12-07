"""Download the two OpenCV face models into data/models.

YuNet finds the face and SFace compares two faces. Both are ONNX files from
the OpenCV model zoo, run on the CPU by opencv-python-headless. Re-running
skips files that are already present.
"""

import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.settings import model_dir

BASE = "https://github.com/opencv/opencv_zoo/raw/main/models"
MODELS = {
    "face_detection_yunet_2023mar.onnx": f"{BASE}/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    "face_recognition_sface_2021dec.onnx": f"{BASE}/face_recognition_sface/face_recognition_sface_2021dec.onnx",
}
# A Git LFS pointer is a few hundred bytes. Anything this small is not a model.
MIN_BYTES = 100_000


def main() -> int:
    folder = model_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for name, url in MODELS.items():
        dest = folder / name
        if dest.exists() and dest.stat().st_size >= MIN_BYTES:
            print(f"have {name}")
            continue
        print(f"downloading {name}")
        tmp = dest.with_suffix(".part")
        try:
            urllib.request.urlretrieve(url, tmp)
        except Exception as exc:
            print(f"FAIL: could not download {name}: {exc}")
            return 1
        if tmp.stat().st_size < MIN_BYTES:
            tmp.unlink()
            print(f"FAIL: {name} downloaded as a placeholder, not a model. Download it from {url}")
            return 1
        tmp.replace(dest)
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
