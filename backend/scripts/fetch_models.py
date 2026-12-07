"""Download the face models (YuNet MIT, SFace Apache-2.0) from the official OpenCV model zoo."""
import urllib.request
from pathlib import Path

BASE = "https://github.com/opencv/opencv_zoo/raw/main/models/"
FILES = ["face_detection_yunet/face_detection_yunet_2023mar.onnx", "face_recognition_sface/face_recognition_sface_2021dec.onnx",
         "face_detection_yunet/LICENSE", "face_recognition_sface/LICENSE"]
out = Path(__file__).resolve().parents[1] / "models"
out.mkdir(exist_ok=True)
for f in FILES:
    target = out / f.replace("/", "_")
    if not target.exists():
        print("downloading", f)
        urllib.request.urlretrieve(BASE + f, target)
print("models in", out)
