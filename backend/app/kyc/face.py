"""Face detection, matching and head-pose (OpenCV YuNet, MIT + SFace, Apache-2.0).

Measured on the dev laptop (docs/03 §3.3): ~8 ms detection + ~7 ms embedding per face;
same person 0.59–0.78 cosine (including a degraded ID-card photo), different people
0.04–0.25. OpenCV's published SFace threshold is 0.363 (LFW 99.60 %).

Embeddings are computed on demand and never stored (DPDP data minimisation).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

MODELS = Path(__file__).resolve().parents[2] / "models"
YUNET = MODELS / "face_detection_yunet_face_detection_yunet_2023mar.onnx"
SFACE = MODELS / "face_recognition_sface_face_recognition_sface_2021dec.onnx"

MATCH = 0.45     # policy: confident match
REVIEW = 0.363   # OpenCV/LFW threshold: below this is "not the same person"
SAME_SESSION = 0.55  # liveness frames must all be the same person


class NoFace(ValueError):
    pass


@dataclass(slots=True)
class Face:
    box: tuple[float, float, float, float]
    score: float
    landmarks: np.ndarray  # 5×2: right eye, left eye, nose tip, right mouth corner, left mouth corner
    feature: np.ndarray
    image_size: tuple[int, int]

    @property
    def yaw(self) -> float:
        """Signed horizontal head turn, ≈ nose offset from the eye midpoint in eye-distances.
        Positive = nose towards the image's right (person turned to *their* left)."""
        re, le, nose = self.landmarks[0], self.landmarks[1], self.landmarks[2]
        mid = (re + le) / 2
        eye_dist = float(np.linalg.norm(le - re)) or 1.0
        return float((nose[0] - mid[0]) / eye_dist)

    @property
    def pitch(self) -> float:
        """Signed vertical offset of the nose below the eye line relative to the mouth, ~0.5 frontal."""
        re, le, nose, rm, lm = self.landmarks
        eye_y = (re[1] + le[1]) / 2
        mouth_y = (rm[1] + lm[1]) / 2
        span = float(mouth_y - eye_y) or 1.0
        return float((nose[1] - eye_y) / span)


class FaceEngine:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._det = None
        self._rec = None

    @property
    def available(self) -> bool:
        return YUNET.exists() and SFACE.exists()

    def _load(self):
        if self._det is None:
            if not self.available:
                raise RuntimeError("Face models missing. Run: python scripts/fetch_models.py")
            self._det = cv2.FaceDetectorYN.create(str(YUNET), "", (320, 320), 0.8, 0.3, 5000)
            self._rec = cv2.FaceRecognizerSF.create(str(SFACE), "")
        return self._det, self._rec

    def analyse(self, image_bytes: bytes, max_side: int = 640) -> Face:
        arr = np.frombuffer(image_bytes, np.uint8)
        img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
        if img is None:
            raise NoFace("This file is not an image we can read.")
        h, w = img.shape[:2]
        scale = min(1.0, max_side / max(h, w))
        if scale < 1:
            img = cv2.resize(img, (int(w * scale), int(h * scale)))
        with self._lock:  # OpenCV DNN objects are not thread-safe; calls are ~15 ms
            det, rec = self._load()
            det.setInputSize((img.shape[1], img.shape[0]))
            _, faces = det.detect(img)
            if faces is None or len(faces) == 0:
                raise NoFace("No face found. Make sure your whole face is visible and well lit.")
            face = max(faces, key=lambda f: f[2] * f[3])  # largest face
            feature = rec.feature(rec.alignCrop(img, face)).copy()
        return Face(tuple(float(x) for x in face[:4]), float(face[14]), face[4:14].reshape(5, 2).astype(float), feature,
                    (img.shape[1], img.shape[0]))

    def similarity(self, a: Face, b: Face) -> float:
        with self._lock:
            _, rec = self._load()
            return float(rec.match(a.feature, b.feature, cv2.FaceRecognizerSF_FR_COSINE))


def verdict(score: float) -> str:
    return "MATCH" if score >= MATCH else "REVIEW" if score >= REVIEW else "NO_MATCH"
